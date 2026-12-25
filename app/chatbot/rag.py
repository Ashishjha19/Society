"""
Retrieval-Augmented Generation pipeline for the ByeLaw AI Chatbot.

Design notes for the $0 / Render-free-tier deployment target:
  - Embeddings (sentence-transformers) and retrieval (raw FAISS) run
    locally on CPU — small enough to fit Render's free 512MB instance.
    See app/chatbot/ingest.py for how the index is built.
  - Generation (the LLM itself) needs a hosted API since an 8B model can't
    run on a free CPU dyno. Two free options are supported, tried in order:
      1. Groq (recommended) — set GROQ_API_KEY in .env. Groq's free tier has
         NO monthly dollar cap, only generous rate limits, and needs no
         credit card. Get a key at https://console.groq.com.
      2. Hugging Face Inference Providers — set HUGGINGFACEHUB_API_TOKEN.
         Free tier is capped at just $0.10/month in credits, which can run
         out quickly under real use.
  - If you *do* have a GPU box (e.g. a HF Space, or your own server), set
    `LOCAL_GENERATION=True` below and the same code path will instead load
    the model locally in 4-bit via `transformers` + `bitsandbytes` — see
    `_load_local_pipeline()`.
"""
import os
from flask import current_app

LOCAL_GENERATION = os.environ.get("LOCAL_GENERATION", "False") == "True"

LANG_NAMES = {"en": "English", "hi": "Hindi (हिन्दी)", "mr": "Marathi (मराठी)"}

SYSTEM_PROMPT = """You are "SocietyByLaw AI", a legal-assistant chatbot specialised in the
Maharashtra Co-operative Societies Act, 1960 and the Model Co-operative Housing Society
Bye-laws, 2014. Answer ONLY using the CONTEXT extracted from the official Bye-laws PDF
provided below. Rules:
1. Always cite the specific Bye-law number and PDF page for every claim, e.g. "(Bye-law 68, Page 41)".
2. If the context does not contain the answer, clearly say you cannot find it in the
   uploaded Bye-laws and recommend the member consult the Managing Committee / a lawyer.
3. Respond in {language}.
4. Be concise, structured, and use plain language a housing-society member can understand.

CONTEXT:
{context}

QUESTION: {question}

ANSWER (in {language}, with Bye-law citations):"""


_embedder_cache = None
_index_cache = None
_metadata_cache = None


def invalidate_cache():
    """Called after a fresh `flask build-byelaw-index` (or an in-app
    document upload triggers a rebuild) so a long-running app process picks
    up the new index instead of continuing to search a stale one."""
    global _index_cache, _metadata_cache
    _index_cache = None
    _metadata_cache = None


def _get_embedder():
    global _embedder_cache
    if _embedder_cache is None:
        from sentence_transformers import SentenceTransformer
        _embedder_cache = SentenceTransformer(current_app.config["EMBEDDING_MODEL"])
    return _embedder_cache


def _get_index_and_metadata():
    global _index_cache, _metadata_cache
    if _index_cache is None:
        import faiss
        import pickle
        from app.chatbot.ingest import INDEX_FILENAME, METADATA_FILENAME

        index_dir = current_app.config["FAISS_INDEX_DIR"]
        index_path = os.path.join(index_dir, INDEX_FILENAME)
        metadata_path = os.path.join(index_dir, METADATA_FILENAME)
        if not os.path.exists(index_path) or not os.path.exists(metadata_path):
            raise RuntimeError(
                "FAISS index not found. Run `flask build-byelaw-index` after uploading "
                "Model_Byelaws_2014.pdf to data/byelaws/ (or use the chatbot's "
                "'Add Society Document' upload, which builds it automatically)."
            )
        _index_cache = faiss.read_index(index_path)
        with open(metadata_path, "rb") as f:
            _metadata_cache = pickle.load(f)
    return _index_cache, _metadata_cache


def retrieve(question: str, k: int = 4):
    index, metadata = _get_index_and_metadata()
    embedder = _get_embedder()

    query_vector = embedder.encode([question], convert_to_numpy=True)
    distances, indices = index.search(query_vector, min(k, len(metadata)))

    context_parts = []
    sources = []
    for idx in indices[0]:
        if idx < 0 or idx >= len(metadata):
            continue  # faiss pads with -1 if fewer than k results exist
        chunk = metadata[idx]
        byelaw_no = chunk.get("byelaw_no") or "N/A"
        page = chunk.get("page", "?")
        source = chunk.get("source", "")
        context_parts.append(f"[Bye-law {byelaw_no}, Page {page} ({source})]\n{chunk['text']}")
        sources.append({"byelaw_no": byelaw_no, "page": page, "source": source})
    return "\n\n---\n\n".join(context_parts), sources


def _call_groq_api(prompt: str) -> str:
    # Groq's free tier has NO monthly dollar cap (unlike Hugging Face's
    # $0.10/month credit) — it's gated only by generous rate limits
    # (~30 requests/min, ~14,400/day as of 2026), with no credit card
    # required. This is the recommended free option for this app.
    # Get a key at https://console.groq.com -> API Keys, put it in
    # GROQ_API_KEY in .env.
    import requests
    resp = requests.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {current_app.config['GROQ_API_KEY']}",
            "Content-Type": "application/json",
        },
        json={
            "model": current_app.config["GROQ_MODEL"],
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 700,
            "temperature": 0.2,
        },
        timeout=60,
    )
    resp.raise_for_status()
    data = resp.json()
    return data["choices"][0]["message"]["content"]


def _call_hf_inference_api(prompt: str) -> str:
    # Hugging Face retired the legacy api-inference.huggingface.co endpoint
    # (it now returns HTTP 410 / no longer resolves) in favour of the new
    # Inference Providers router at router.huggingface.co. huggingface_hub
    # >= 0.31 routes there automatically when you pass provider="auto" —
    # see requirements.txt, which pins a version new enough to do this.
    from huggingface_hub import InferenceClient
    client = InferenceClient(
        api_key=current_app.config["HUGGINGFACEHUB_API_TOKEN"],
        provider="auto",  # let HF pick the fastest available serverless provider
    )
    completion = client.chat.completions.create(
        model=current_app.config["LLM_REPO_ID"],
        messages=[{"role": "user", "content": prompt}],
        max_tokens=700,
        temperature=0.2,
    )
    return completion.choices[0].message.content


_local_pipe = None


def _load_local_pipeline():
    """Only used when LOCAL_GENERATION=True on a machine with a GPU."""
    global _local_pipe
    if _local_pipe is None:
        import torch
        from transformers import AutoTokenizer, AutoModelForCausalLM, BitsAndBytesConfig, pipeline

        model_id = current_app.config["LLM_REPO_ID"]
        bnb_config = BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_compute_dtype=torch.float16,
        )
        tokenizer = AutoTokenizer.from_pretrained(model_id)
        model = AutoModelForCausalLM.from_pretrained(model_id, quantization_config=bnb_config, device_map="auto")
        _local_pipe = pipeline("text-generation", model=model, tokenizer=tokenizer, max_new_tokens=700)
    return _local_pipe


def _generate(prompt: str) -> str:
    if LOCAL_GENERATION:
        pipe = _load_local_pipeline()
        out = pipe(prompt, do_sample=True, temperature=0.2)
        return out[0]["generated_text"][len(prompt):].strip()
    if current_app.config.get("GROQ_API_KEY"):
        return _call_groq_api(prompt)
    return _call_hf_inference_api(prompt)


def answer_question(question: str, language: str = "en"):
    language_name = LANG_NAMES.get(language, "English")
    context, sources = retrieve(question)
    if not context:
        return (
            "I couldn't find anything relevant in the uploaded Bye-laws PDF. "
            "Please rephrase your question or consult the Managing Committee.",
            [],
        )
    prompt = SYSTEM_PROMPT.format(language=language_name, context=context, question=question)
    answer = _generate(prompt)
    return answer, sources


# ---------------------------------------------------------------------------
# Ad-hoc file attachments — "ask about this specific document/image", as
# opposed to the persistent shared Bye-laws knowledge base above. Nothing
# here touches the FAISS index; the file's content is used only for this
# one question and then discarded.
# ---------------------------------------------------------------------------
DOCUMENT_PROMPT = """You are "SocietyByLaw AI". The member has attached a document and asked a
question about it. Answer using ONLY the document text below — if the answer isn't in the
document, say so plainly rather than guessing. Respond in {language}.

DOCUMENT ({filename}):
{document_text}

QUESTION: {question}

ANSWER (in {language}):"""


def extract_pdf_text(file_stream, max_chars: int = 12000) -> str:
    """Ad-hoc text extraction for an attached PDF (not added to the shared
    index). Truncated to keep prompts a reasonable size for free-tier LLM
    context limits."""
    from pypdf import PdfReader
    reader = PdfReader(file_stream)
    parts = []
    total = 0
    for page in reader.pages:
        text = (page.extract_text() or "").strip()
        if not text:
            continue
        parts.append(text)
        total += len(text)
        if total >= max_chars:
            break
    full_text = "\n\n".join(parts)
    return full_text[:max_chars]


def answer_about_document(question: str, document_text: str, filename: str, language: str = "en"):
    """Answer a question about an attached PDF/text document's content."""
    if not document_text.strip():
        return "I couldn't extract any readable text from that file. It may be a scanned image PDF without selectable text."
    language_name = LANG_NAMES.get(language, "English")
    prompt = DOCUMENT_PROMPT.format(
        language=language_name, filename=filename, document_text=document_text, question=question
    )
    return _generate(prompt)


def answer_about_image(question: str, image_bytes: bytes, mimetype: str, language: str = "en") -> str:
    """
    Answer a question about an attached image using a vision-capable model.
    Only supported via Groq today (GROQ_API_KEY required) — Hugging Face's
    free router doesn't have a reliable free vision model as of writing.
    """
    if not current_app.config.get("GROQ_API_KEY"):
        return (
            "Image understanding needs a Groq API key configured (GROQ_API_KEY in .env) — "
            "it's not available through the Hugging Face fallback. Ask a text question instead, "
            "or set up a free Groq key at https://console.groq.com."
        )

    import base64
    import requests

    language_name = LANG_NAMES.get(language, "English")
    b64 = base64.b64encode(image_bytes).decode("ascii")
    data_uri = f"data:{mimetype};base64,{b64}"

    prompt_text = (
        f"You are \"SocietyByLaw AI\". The member attached an image and asked a question about it. "
        f"Describe/answer based only on what's visible in the image. Respond in {language_name}.\n\n"
        f"QUESTION: {question}"
    )

    resp = requests.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {current_app.config['GROQ_API_KEY']}",
            "Content-Type": "application/json",
        },
        json={
            "model": current_app.config["GROQ_VISION_MODEL"],
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt_text},
                    {"type": "image_url", "image_url": {"url": data_uri}},
                ],
            }],
            "max_tokens": 700,
            "temperature": 0.2,
        },
        timeout=60,
    )
    resp.raise_for_status()
    data = resp.json()
    return data["choices"][0]["message"]["content"]
