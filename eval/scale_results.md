# Scale test (2026-10-29T11:10:05+00:00)

Machine: win32, 24 CPUs, models on the GPU

## 250 documents, 815 passages

Reading: 250 documents in 20.5 s (731.3 a minute; queue full 0 times). Failed: 0. Memory 2193.6 MB; database 0.3 MB; vector store 8.3 MB.

| Page | ms | KB |
|---|---|---|
| document list | 21.6 | 104.7 |
| document usage | 16.0 | 35.5 |
| workspaces | 11.0 | 0.2 |
| tasks | 16.9 | 0.0 |
| graph (first) | 119.1 | 38.9 |
| graph (again) | 17.6 | 38.9 |

| Search | median ms | p95 ms | found the fact |
|---|---|---|---|
| keyword index build + first search | 69.1 | | |
| keyword | 1.4 | 1.9 | 40/40 |
| dense | 13.9 | 21.1 | 16/40 |
| hybrid | 13.3 | 17.8 | 40/40 |
| hybrid + rerank | 127.9 | 154.1 | 40/40 |

Agent list_documents: 4.6 ms.

## 1000 documents, 3313 passages

Reading: 750 documents in 68.3 s (659.1 a minute; queue full 105 times). Failed: 0. Memory 2251.5 MB; database 0.7 MB; vector store 26.1 MB.

| Page | ms | KB |
|---|---|---|
| document list | 33.3 | 418.6 |
| document usage | 19.8 | 142.0 |
| workspaces | 12.4 | 0.2 |
| tasks | 15.8 | 0.0 |
| graph (first) | 376.9 | 28.7 |
| graph (again) | 31.5 | 28.7 |

| Search | median ms | p95 ms | found the fact |
|---|---|---|---|
| keyword index build + first search | 377.7 | | |
| keyword | 7.4 | 8.4 | 40/40 |
| dense | 29.1 | 35.4 | 4/40 |
| hybrid | 43.5 | 46.2 | 40/40 |
| hybrid + rerank | 127.8 | 153.8 | 40/40 |

Agent list_documents: 14.4 ms.

## 2000 documents, 6589 passages

Reading: 1000 documents in 90.8 s (660.9 a minute; queue full 173 times). Failed: 0. Memory 2320.1 MB; database 1.3 MB; vector store 49.4 MB.

| Page | ms | KB |
|---|---|---|
| document list | 47.3 | 837.2 |
| document usage | 21.1 | 284.0 |
| workspaces | 10.1 | 0.2 |
| tasks | 21.3 | 0.0 |
| graph (first) | 539.9 | 26.6 |
| graph (again) | 23.4 | 26.6 |

| Search | median ms | p95 ms | found the fact |
|---|---|---|---|
| keyword index build + first search | 482.4 | | |
| keyword | 15.8 | 18.0 | 40/40 |
| dense | 36.7 | 50.2 | 3/40 |
| hybrid | 53.1 | 72.0 | 40/40 |
| hybrid + rerank | 151.7 | 174.4 | 40/40 |

Agent list_documents: 18.9 ms.

## 3000 documents, 9849 passages

Reading: 1000 documents in 89.4 s (671.4 a minute; queue full 137 times). Failed: 0. Memory 2377.7 MB; database 1.9 MB; vector store 75.3 MB.

| Page | ms | KB |
|---|---|---|
| document list | 66.0 | 1255.6 |
| document usage | 26.7 | 426.0 |
| workspaces | 10.4 | 0.2 |
| tasks | 14.7 | 0.0 |
| graph (first) | 1227.9 | 26.0 |
| graph (again) | 52.5 | 26.0 |

| Search | median ms | p95 ms | found the fact |
|---|---|---|---|
| keyword index build + first search | 1483.6 | | |
| keyword | 23.6 | 34.3 | 40/40 |
| dense | 69.0 | 77.9 | 4/40 |
| hybrid | 98.4 | 105.9 | 40/40 |
| hybrid + rerank | 162.3 | 215.7 | 40/40 |

Agent list_documents: 32.8 ms.
