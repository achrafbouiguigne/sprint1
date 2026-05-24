import os
import json
import logging
import asyncio
import redis
from sentence_transformers import SentenceTransformer
from transformers import pipeline
from keybert import KeyBERT
import sys

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from common.streams import Streams
from common.publisher import publish_event
from common.consumer import start_consumer
from common.serialization import encode_embedding

logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(message)s')
logger = logging.getLogger(__name__)

CATEGORIES = [
    "AI and Machine Learning",
    "Frontend Web Development",
    "Backend Web Development",
    "DevOps and Cloud Infrastructure",
    "Databases",
    "Programming Languages",
    "Cybersecurity",
    "Mobile Development",
    "Data Engineering"
]

CATEGORY_MAP = {
    "AI and Machine Learning": "AI",
    "Frontend Web Development": "Frontend",
    "Backend Web Development": "Backend",
    "DevOps and Cloud Infrastructure": "DevOps",
    "Databases": "Database",
    "Programming Languages": "Languages",
    "Cybersecurity": "Security",
    "Mobile Development": "Mobile",
    "Data Engineering": "DataEng"
}

class NLPModels:
    def __init__(self):
        logger.info("⏳ Loading KeyBERT...")
        self.keybert = KeyBERT()
        
        logger.info("⏳ Loading Zero-Shot Classifier (DeBERTa-v3-base-mnli-fever-anli)...")
        self.classifier = pipeline(
            "zero-shot-classification",
            model="MoritzLaurer/DeBERTa-v3-base-mnli-fever-anli"
        )
        
        logger.info("⏳ Loading Sentence Transformer (all-MiniLM-L6-v2)...")
        self.embedder = SentenceTransformer("all-MiniLM-L6-v2")
        logger.info("✅ All ML models loaded.")

models = NLPModels()
redis_client = redis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379"))

async def extract_keywords(text):
    loop = asyncio.get_running_loop()
    def _run():
        kw = models.keybert.extract_keywords(
            text, keyphrase_ngram_range=(1, 3), stop_words='english', top_n=5, diversity=0.7
        )
        return [{"text": k[0], "score": round(k[1], 3)} for k in kw]
    return await loop.run_in_executor(None, _run)

async def classify_text(text):
    loop = asyncio.get_running_loop()
    def _run():
        res = models.classifier(
            text, candidate_labels=CATEGORIES, multi_label=True,
            hypothesis_template="This text discusses {}."
        )
        scores = {CATEGORY_MAP[label]: score for label, score in zip(res['labels'], res['scores'])}
        
        primary = "Other"
        secondary = []
        best_score = 0
        
        for cat, score in scores.items():
            if score > best_score:
                best_score = score
                if score > 0.5:
                    primary = cat
            elif score > 0.4:
                secondary.append(cat)
                
        return {
            "primary_category": primary,
            "secondary_categories": secondary,
            "category_scores": scores,
            "confidence": best_score
        }
    return await loop.run_in_executor(None, _run)

async def generate_embedding(text):
    loop = asyncio.get_running_loop()
    def _run():
        return models.embedder.encode(text, normalize_embeddings=True).tolist()
    return await loop.run_in_executor(None, _run)

def handle_post_filtered_it(event_data):
    # event_data is the envelope. The actual post payload is a JSON string in 'data'
    try:
        post = json.loads(event_data.get('data', '{}'))
    except Exception as e:
        logger.error(f"Failed to parse event data: {e}")
        return

    text = f"{post.get('title', '')} {post.get('content', '')}".strip()
    if len(text) < 10:
        logger.warning(f"Text too short for post {post.get('external_id')}. Raw event_data: {event_data}")
        return

    # Run ML tasks synchronously in this handler (asyncio wrapper)
    async def run_pipeline():
        kw_task = extract_keywords(text)
        class_task = classify_text(text)
        emb_task = generate_embedding(text)
        
        keywords, classification, embedding = await asyncio.gather(kw_task, class_task, emb_task)
        
        enriched_post = {
            **post,
            "keywords": keywords,
            "primary_category": classification["primary_category"],
            "secondary_categories": classification["secondary_categories"],
            "category_scores": classification["category_scores"],
            "confidence": classification["confidence"],
            "embedding": encode_embedding(embedding)
        }
        
        publish_event(
            redis_client,
            Streams.POST_ENRICHED,
            "PostEnriched",
            post.get("external_id"),
            "nlp-worker",
            enriched_post
        )
        logger.info(f"✅ Post {post.get('external_id')} enriched. Category: {classification['primary_category']}")

    asyncio.run(run_pipeline())

if __name__ == "__main__":
    logger.info("🚀 NLP Worker V2 starting...")
    start_consumer(
        redis_client,
        Streams.POST_FILTERED_IT,
        "nlp-group",
        "nlp-worker-1",
        handle_post_filtered_it,
        use_idempotency=True
    )