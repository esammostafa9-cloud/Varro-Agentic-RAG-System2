# Scale test (2026-10-30T21:21:11+00:00)

Machine: win32, 24 CPUs, models on the GPU

## 250 documents, 815 passages

Reading: 250 documents in 23.0 s (651.5 a minute; queue full 0 times). Failed: 0. Memory 2201.0 MB; database 0.3 MB; vector store 8.3 MB.

| Page | ms | KB |
|---|---|---|
| document list | 23.7 | 104.7 |
| document usage | 13.9 | 35.5 |
| workspaces | 9.3 | 0.2 |
| tasks | 17.6 | 0.0 |
| graph (first) | 130.9 | 39.0 |
| graph (again) | 22.5 | 39.0 |

| Search | median ms | p95 ms | found the fact |
|---|---|---|---|
| keyword index build + first search | 98.2 | | |
| keyword index after one document changes | 2.2 | | |
| keyword | 1.0 | 1.5 | 40/40 |
| dense | 11.7 | 21.9 | 16/40 |
| hybrid | 12.7 | 27.4 | 40/40 |
| hybrid + rerank | 119.5 | 140.2 | 40/40 |

Agent list_documents: 14.8 ms.

## 1000 documents, 3313 passages

Reading: 750 documents in 73.0 s (616.8 a minute; queue full 120 times). Failed: 0. Memory 2272.9 MB; database 0.7 MB; vector store 26.1 MB.

| Page | ms | KB |
|---|---|---|
| document list | 31.1 | 418.6 |
| document usage | 18.5 | 142.0 |
| workspaces | 9.7 | 0.2 |
| tasks | 13.1 | 0.0 |
| graph (first) | 340.8 | 28.8 |
| graph (again) | 37.2 | 28.8 |

| Search | median ms | p95 ms | found the fact |
|---|---|---|---|
| keyword index build + first search | 384.7 | | |
| keyword index after one document changes | 1.9 | | |
| keyword | 1.8 | 4.2 | 40/40 |
| dense | 19.3 | 22.8 | 4/40 |
| hybrid | 29.2 | 40.4 | 40/40 |
| hybrid + rerank | 123.0 | 152.1 | 40/40 |

Agent list_documents: 8.8 ms.

## 2000 documents, 6589 passages

Reading: 1000 documents in 97.8 s (613.2 a minute; queue full 180 times). Failed: 0. Memory 2341.2 MB; database 1.3 MB; vector store 49.3 MB.

| Page | ms | KB |
|---|---|---|
| document list | 55.2 | 837.2 |
| document usage | 24.0 | 284.0 |
| workspaces | 16.8 | 0.2 |
| tasks | 14.9 | 0.0 |
| graph (first) | 768.4 | 26.6 |
| graph (again) | 44.7 | 26.6 |

| Search | median ms | p95 ms | found the fact |
|---|---|---|---|
| keyword index build + first search | 732.2 | | |
| keyword index after one document changes | 3.0 | | |
| keyword | 7.9 | 10.2 | 40/40 |
| dense | 50.0 | 60.0 | 3/40 |
| hybrid | 67.1 | 80.6 | 40/40 |
| hybrid + rerank | 145.0 | 168.4 | 40/40 |

Agent list_documents: 18.9 ms.

## 3000 documents, 9849 passages

Reading: 1000 documents in 96.9 s (619.3 a minute; queue full 170 times). Failed: 0. Memory 2420.1 MB; database 1.8 MB; vector store 75.3 MB.

| Page | ms | KB |
|---|---|---|
| document list | 76.6 | 1255.6 |
| document usage | 30.0 | 426.0 |
| workspaces | 17.1 | 0.2 |
| tasks | 16.6 | 0.0 |
| graph (first) | 1196.1 | 26.0 |
| graph (again) | 44.7 | 26.0 |

| Search | median ms | p95 ms | found the fact |
|---|---|---|---|
| keyword index build + first search | 1188.5 | | |
| keyword index after one document changes | 2.3 | | |
| keyword | 11.7 | 19.8 | 40/40 |
| dense | 50.4 | 73.7 | 4/40 |
| hybrid | 89.3 | 111.9 | 40/40 |
| hybrid + rerank | 162.2 | 222.8 | 40/40 |

Agent list_documents: 38.1 ms.
