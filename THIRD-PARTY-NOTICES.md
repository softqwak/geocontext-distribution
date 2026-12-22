# Сторонние компоненты поставки

- `llama.cpp` server — MIT, используется в OCI-образах `embedding` и `reranker`. Зависимости образа сохраняют собственные лицензии.
- Модель эмбеддингов `BAAI/bge-m3` (GGUF Q8_0, `gpustack/bge-m3-GGUF`) — MIT.
- Модель реранкера `BAAI/bge-reranker-v2-m3` (GGUF Q8_0, `gpustack/bge-reranker-v2-m3-GGUF`) — Apache-2.0.
- `Qdrant` — Apache-2.0, используется в профиле RAG и `minimal-ai`.
- `Caddy` — Apache-2.0, используется в шлюзе и `rag-relay`.

Тексты лицензий моделей и их исходные репозитории: https://huggingface.co/BAAI/bge-m3 и https://huggingface.co/BAAI/bge-reranker-v2-m3.
