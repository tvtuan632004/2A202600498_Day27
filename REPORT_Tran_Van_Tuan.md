# Bao cao bai lab Day27 - Track 3: HITL PR Review Agent

**Ho va ten:** Tran Van Tuan  
**Bai lab:** Day27 - Track 3: Human-in-the-Loop PR Review Agent  
**Ngay hoan thanh:** 15/05/2026

## 1. Muc tieu bai lam

Bai lab yeu cau xay dung mot agent review pull request co human-in-the-loop bang LangGraph, gom:

- Doc PR va phan tich diff.
- Route theo confidence thanh 3 nhanh: `auto_approve`, `human_approval`, `escalate`.
- Tam dung bang `interrupt()` de reviewer phe duyet hoac tra loi cau hoi.
- Ghi audit trail co cau truc vao SQLite.
- Cung cap giao dien Streamlit de reviewer thao tac tren web.

## 2. Cac phan da hoan thanh

### Exercise 1 - Confidence routing

Da hoan thanh:

- `node_analyze`: goi LLM voi `with_structured_output(PRAnalysis)`.
- `node_route`: route theo nguong confidence trong `common/schemas.py`.
- Hoan thien graph wiring tu `START` den cac node terminal.

Ket qua:

- Confidence cao se di vao `auto_approve`.
- Confidence trung binh se di vao `human_approval`.
- Confidence thap se di vao `escalate`.

### Exercise 2 - HITL voi `interrupt()`

Da hoan thanh:

- `node_human_approval` gui payload gom summary, reasoning, comments va diff preview.
- Graph duoc compile voi `MemorySaver`.
- Them vong lap resume bang `Command(resume=...)`.

Ket qua:

- Reviewer co the chon `approve`, `reject` hoac `edit`.
- Sau khi resume, agent tiep tuc den node `commit`.

### Exercise 3 - Escalation voi reviewer Q&A

Da hoan thanh:

- Prompt analyzer sinh `escalation_questions` khi confidence thap.
- `node_escalate` dung `interrupt()` de hoi reviewer cac cau hoi cu the.
- `node_synthesize` tong hop lai review dua tren cau tra loi cua reviewer.
- Noi luong `escalate -> synthesize -> commit`.

Ket qua:

- PR rui ro cao khong bi phe duyet qua loa.
- Agent thu thap them ngu canh truoc khi dua ra review cuoi.

### Exercise 4 - Audit trail SQLite

Da hoan thanh:

- Ham `audit()` ghi `AuditEntry` vao bang `audit_events`.
- Ghi audit cho cac buoc:
  - `fetch_pr`
  - `analyze`
  - `route`
  - `human_approval`
  - `escalate`
  - `synthesize`
  - `commit`
  - `auto_approve`
- Su dung `AsyncSqliteSaver` de ho tro resume ben vung.
- Xu ly lai vi tri ghi audit trong cac node co `interrupt()` de tranh ghi duplicate event sau khi resume.

Ket qua:

- Moi buoc co log day du theo schema.
- Co the replay session bang module `audit.replay`.

### Exercise 5 - Streamlit approval UI

Da hoan thanh:

- Form nhap PR URL.
- Renderer cho:
  - `approval_request`
  - `escalation`
- Logic resume bang `Command(resume=...)`.
- Luu `thread_id` trong `st.session_state`.
- Sidebar hien thi cac session gan day tu bang `audit_events`.

Ket qua:

- Reviewer co the thao tac tren giao dien web thay vi terminal.

## 3. Kiem thu da thuc hien

Da chay:

```bash
python -m compileall exercises app.py common audit
```

Ket qua:

- Tat ca file Python compile thanh cong.

Da kiem tra graph build:

- Exercise 1 graph build thanh cong.
- Exercise 2 graph build thanh cong.
- Exercise 3 graph build thanh cong.
- Exercise 4 graph build thanh cong.

Da chay smoke test offline voi mock cho GitHub, LLM va post comment de kiem tra:

- Nhanh `auto_approve`.
- Nhanh `human_approval`.
- Nhanh `escalate`.
- `interrupt()` va `resume`.
- Tong hop lai review sau escalation.
- Audit trail SQLite.

Ket qua smoke test:

```text
offline_smoke_ok
```

Da khoi dong Streamlit thanh cong bang:

```bash
python -m streamlit run app.py --server.headless true --server.port 8501
```

Ket qua:

- Ung dung Streamlit khoi dong thanh cong tren `http://localhost:8501`.

## 4. Ghi chu ve moi truong

Trong moi truong hien tai:

- Chua co file `.env`, vi vay chua the chay demo that voi GitHub va OpenRouter.
- Lenh `uv` chua duoc cai san tren may hien tai.

De chay demo day du theo README can:

1. Cai `uv`.
2. Tao `.env` tu `.env.example`.
3. Dien:
   - `OPENROUTER_API_KEY`
   - `GITHUB_TOKEN`

Sau do co the chay:

```bash
uv run python exercises/exercise_1_confidence.py --pr https://github.com/VinUni-AI20k/PR-Demo/pull/1
uv run python exercises/exercise_3_escalation.py --pr https://github.com/VinUni-AI20k/PR-Demo/pull/2
uv run streamlit run app.py
```

## 5. Ket luan

Bai lam da hoan thanh day du cac yeu cau trong README:

- HITL agent
- Confidence-based routing
- Escalation flow
- Structured audit trail
- Streamlit approval UI

He thong da duoc kiem tra offline day du cac luong chinh va san sang de chay demo that khi co credential hop le.
