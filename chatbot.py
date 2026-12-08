import json
import pickle
import os
import nltk
import random
import sklearn
import spacy
from nltk.stem import WordNetLemmatizer
from nltk.corpus import stopwords
from sentence_transformers import SentenceTransformer
from sklearn.metrics.pairwise import cosine_similarity
import numpy as np
from spellchecker import SpellChecker

#imports for gemini
from dotenv import load_dotenv
from google import genai
from google.genai import types

#imports for RAG
import chromadb
from ingest import DB_PATH, COLLECTION_NAME, get_embedding_function

#LODING MODELS AND DATA 
model = pickle.load(open('model.pkl', 'rb'))
vectorizer = pickle.load(open('vectorizer.pkl', 'rb'))
nlp = spacy.load("en_core_web_sm")
embed_model = SentenceTransformer('all-MiniLM-L6-v2')
spell = SpellChecker()

conversation_context = {
    "last_intent": None
}

custom_words = ['dsa', 'cv', 'api', 'ml', 'hr']
spell.word_frequency.load_words(custom_words)

with open('intents.json') as file:
    data = json.load(file)

lemmatizer = WordNetLemmatizer()
stop_words = set(stopwords.words('english'))


#GEMINI SETUP
load_dotenv()
MODEL_NAME = "gemini-3.5-flash-lite"
SYSTEM_PROMPT = """You are PrepBot, a placement preparation assistant for college
students in India. Help with DSA, aptitude, resumes, HR and technical interviews,
CS fundamentals (OS, DBMS, CN, OOPs) and company-specific prep.
Be clear, practical and reasonably concise. Use short examples where they help.
If the student writes in Hinglish or makes typos, understand them and reply in
simple English. If a question is unrelated to placements or studies, politely
steer back to placement prep.
Answer directly. Do not greet or introduce yourself unless the student greets you first."""

gemini_client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))

#CHAT SESSION (remembers earlier messages, ONE shared session for everyone)
chat_session = gemini_client.chats.create(
    model=MODEL_NAME,
    config=types.GenerateContentConfig(system_instruction=SYSTEM_PROMPT),
)

SMALL_TALK_TAGS = {"greeting", "small_talk", "goodbye"} #ONLY intents answered by the old system


# NEW (RAG): connect to the ChromaDB knowledge base built by ingest.py
TOP_K = 3                  # how many chunks to fetch per question
RAG_DISTANCE_CUTOFF = 0.6  # chunks with distance above this are treated as "not relevant"
                           # (lower distance = closer match). Tune after testing.

chroma_client = chromadb.PersistentClient(path=DB_PATH)
collection = chroma_client.get_collection(
    name=COLLECTION_NAME,
    embedding_function=get_embedding_function(),
)
def retrieve_chunks(query):
    """Search ChromaDB and return only the chunks close enough to be relevant."""
    results = collection.query(query_texts=[query], n_results=TOP_K)
    chunks = []
    for doc, meta, dist in zip(
        results["documents"][0],
        results["metadatas"][0],
        results["distances"][0],
    ):
        print(f"[DEBUG] Retrieved {meta['source']} chunk {meta['chunk']} | distance {dist:.2f}")
        if dist <= RAG_DISTANCE_CUTOFF:
            chunks.append({"text": doc, "source": meta["source"]})
    return chunks

def build_rag_prompt(question, chunks):
    """Augment step: put the retrieved chunks and the question into one prompt."""
    context = "\n\n".join(
        f"[{i}] (source: {c['source']})\n{c['text']}" for i, c in enumerate(chunks, start=1)
    )
    return (
    "Answer the student's question using the context below from PrepBot's "
    "knowledge base. Treat everything in the context as coming from the "
    "knowledge base. Only if you add something that is NOT in the context, "
    "mark that part as general advice.\n\n"
    f"Context:\n{context}\n\n"
    f"Question: {question}"
)



def preprocess(text):
    doc = nlp(text.lower())
    tokens = [
        token.lemma_
        for token in doc
        if token.is_alpha and not token.is_stop
    ]
    return " ".join(tokens)

def correct_spelling(text):
    words = text.split()
    corrected_sentence = []
    
    for i, word in enumerate(words):
        
        if word.lower() in custom_words:
            corrected_sentence.append(word)
            continue
        
        candidates = spell.candidates(word)
        if not candidates:
            corrected_sentence.append(word)
            continue

        best_word = word
        best_score = 0
        for candidate in candidates:
            temp_sentence = words.copy()
            temp_sentence[i] = candidate
            original_embed = embed_model.encode([text])
            new_embed = embed_model.encode([" ".join(temp_sentence)])
            score = cosine_similarity(original_embed, new_embed)[0][0]
            if score > best_score:
                best_score = score
                best_word = candidate
        
        corrected_sentence.append(best_word)
    return " ".join(corrected_sentence)

all_patterns = []
all_tags = []
for intent in data['intents']:
    for pattern in intent['patterns']:
        all_patterns.append(preprocess(pattern))
        all_tags.append(intent['tag'])

pattern_vectors = vectorizer.transform(all_patterns)
pattern_embeddings = embed_model.encode(all_patterns)

def canned_reply(tag):
    for intent in data['intents']:
        if intent['tag'] == tag:
            return random.choice(intent['response'])
    return None


def get_response(user_input):

    # NEW: empty input would be sent to Gemini as an empty message and crash the request
    if not isinstance(user_input, str) or not user_input.strip():
        return "Please type a question and I'll help."
    print(f"[DEBUG] Query: {user_input!r}")
    
    #OLD HARDCODED FOLLOW UP HANDLING REPLACED BY CHAT SESSION

    # followup_phrases = ["tell me more", "more", "what next", "and then", "continue", "go on"]
    
    # if user_input.lower().strip() in followup_phrases:
    #     if conversation_context["last_intent"]:
    
    #         chosen_tag = conversation_context["last_intent"]
    #         conversation_context["last_intent"] = chosen_tag

    #         for intent in data["intents"]:
    #             if intent["tag"] == chosen_tag:
    #                 return "Continuing from earlier: " + random.choice(intent["responses"])

    # corrected_input = correct_spelling(user_input)
    # print(f"[DEBUG] original: {user_input}")
    # print(f"[DEBUG] corrected: {corrected_input}")
    # clean = preprocess(corrected_input)
    
    clean = preprocess(user_input)
    input_vec = vectorizer.transform([clean])

    probs = model.predict_proba(input_vec)
    confidence = np.max(probs[0])
    prediction = model.predict(input_vec)[0]

    print(f"[DEBUG] Intent: {prediction}, Confidence: {confidence:.2f}")
 
    # NEW: the classifier is now a cheap "front door".
    # Greetings, small talk and goodbyes get instant canned replies (no API call).
    # Tune 0.8 after watching the debug prints.  
    
    if confidence >= 0.8 and prediction is SMALL_TALK_TAGS:
        conversation_context["last_intent"] = prediction
        return canned_reply(prediction)

    # NEW (RAG): everything else goes through retrieval, then Gemini
    try:
        chunks = retrieve_chunks(user_input)          # R: Retrieve

        if chunks:
            print(f"[DEBUG] RAG mode: {len(chunks)} relevant chunk(s) found")
            prompt = build_rag_prompt(user_input, chunks)   # A: Augment
            sources = sorted({c["source"] for c in chunks})
        else:
            print("[DEBUG] No relevant chunks, Gemini answers from general knowledge")
            prompt = user_input
            sources = []

        reply = chat_session.send_message(prompt)     # G: Generate
        answer = reply.text or "Hmm, I couldn't come up with an answer. Try rephrasing?"
        if sources:
            answer += f"\n\n(Sources: {', '.join(sources)})"
        return answer
    except Exception as e:
        print(f"[DEBUG] Gemini error: {e}")
        # Safety net: if the API fails (rate limit, no internet), fall back to the old behaviour
        if confidence >= 0.6:
            conversation_context["last_intent"] = prediction
            return canned_reply(prediction)
        return "I'm having trouble reaching my brain right now. Please try again in a moment."


# OLD EMBEDDING FALLBACK
    # else:
    #     print("[DEBUG] Using fallback (embeddings)")

        
    #     user_embedding = embed_model.encode([user_input])
    #     similarity = cosine_similarity(user_embedding, pattern_embeddings)

    #     best_index = np.argmax(similarity)
    #     best_score = np.max(similarity)

    #     print(f"[DEBUG] Similarity Score: {best_score:.2f}")

    #     if best_score >= 0.4:
    #         chosen_tag = all_tags[best_index]
    #     else:
    #         return "I didn’t quite get that. Try asking about resumes, DSA, or interviews."
        
    # conversation_context["last_intent"] = chosen_tag
    
    # for intent in data['intents']:
    #     if intent['tag'] == chosen_tag:
    #         return random.choice(intent['responses'])

if __name__ == "__main__":
    while True:
        user = input("You: ")
        if user.lower() == "exit":
            print("Bot: Bye!")
            break
        response = get_response(user)
        print("Bot: ", response)

