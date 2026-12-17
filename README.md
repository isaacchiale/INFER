# INFER

**Intelligent Navigation and Facility Environment Reasoning**

On-prem internship proof-of-concept (August to December 2026). Opens an IFC or IndoorGML building file and lets you route through it, close doors, see where people would bunch up, and ask questions about the rooms. The source file is never changed.

[![Python](https://img.shields.io/badge/python-3.11-3776AB?logo=python&logoColor=white)](backend)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.128-009688?logo=fastapi&logoColor=white)](backend)
[![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)](frontend)
[![TypeScript](https://img.shields.io/badge/TypeScript-5.8-3178C6?logo=typescript&logoColor=white)](frontend)
[![Three.js](https://img.shields.io/badge/Three.js-0.185-000000?logo=three.js&logoColor=white)](frontend)
[![Status](https://img.shields.io/badge/status-handover%20POC-blue)](docs/INFER-handover.docx)
[![License](https://img.shields.io/badge/license-internal%20%2F%20proprietary-lightgrey)](#license--distribution)

---

## Handover

The document that ships with this repository is [`docs/INFER-handover.docx`](docs/INFER-handover.docx).

- Part A is how to use the workspace.
- Part B is how the software is built, how to run and change it, and what must not be broken.

The line to build on is `master` on this repository.

## Stack

| Layer | Choice |
| --- | --- |
| Backend | Python 3.11, FastAPI, `ifcopenshell`, `networkx` |
| Frontend | React 19, TypeScript, TanStack Start/Router, Vite |
| 3D | That Open Components + Fragments, `web-ifc`, Three.js |
| Graph picture | Cytoscape |
| Chat | Ollama on loopback, `qwen2.5:7b-instruct` |
| Storage | Files under `data/`. No database. |

## Getting started

Requires **Python 3.11+** and **Node 20+**. Full setup, including Ollama, is in the handover (B3). Short form:

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

```powershell
cd frontend
npm install
npm run dev
```

Open the address the frontend terminal prints (often `http://127.0.0.1:5173`). Health: `http://127.0.0.1:8000/health`.

## Repository map

```
INFER/
├─ backend/           FastAPI — ingest, graph, footprints, chat, route shares
├─ frontend/          React — 3D, floor plan, graph, chat
├─ data/              On-prem models and derived JSON (gitignored)
└─ docs/              Handover document only on GitHub
```

## Testing

```powershell
cd backend
pytest

cd frontend
npm test
```

## Security

- API binds to `127.0.0.1` by default.
- Facility files stay under `data/`. Do not upload them to a public cloud tool or a public AI service.
- Chat stays on loopback. There is no cloud LLM in this POC.

## License

Internal government proof-of-concept. Not licensed for external distribution.
