import chromadb
from ingest import DB_PATH, COLLECTION_NAME, get_embedding_function

client = chromadb.PersistentClient(path=DB_PATH)
collection = client.get_collection(
    name=COLLECTION_NAME,
    embedding_function=get_embedding_function(),
)

print(f"Loaded collection with {collection.count()} chunks. Type 'exit' to quit.\n")

while True:
    query = input("Search: ").strip()
    if query.lower() == "exit":
        break
    if not query:
        continue

    results = collection.query(query_texts=[query], n_results=3)

    for doc, meta, dist in zip(
        results["documents"][0],
        results["metadatas"][0],
        results["distances"][0],
    ):
        print(f"\n--- {meta['source']} (chunk {meta['chunk']}) | distance: {dist:.2f} ---")
        print(doc[:400])
    print("\n" + "=" * 60 + "\n")