# Import Ownership Plan

Muc tieu: copy code tu `C2-App-083-main (2)/` sang repo hien tai ma 2 nguoi
khong sua trung file, khong commit folder tham chieu, va giam conflict khi merge.

## Branches

- Nguoi 1 backend: `import/backend-core`
- Nguoi 2 frontend/docs: `import/frontend-docs`
- Integration owner: `import/integration-runtime`

Moi nguoi lam tren branch rieng. Khong commit truc tiep len `main`.

## Folder Tham Chieu

`C2-App-083-main (2)/` chi dung de doc/copy code.

Khong commit folder nay. Truoc khi commit, luon kiem tra:

```bash
git status --short
```

Neu thay dong bat dau bang:

```text
?? C2-App-083-main (2)/
```

thi khong duoc `git add .`.

Nen dung `git add` theo path cu the, vi du:

```bash
git add src/api src/core src/db
```

## Ownership

### Nguoi 1: Backend / API / DB / Agent

Nguoi 1 duoc sua/copy cac path:

```text
src/api/
src/core/
src/db/
src/models/
src/services/
src/agent/
src/ingestion/
src/worker/
alembic/
alembic.ini
tests/
pyproject.toml
```

Nguoi 1 khong sua/copy:

```text
frontend/
docs/
eval/
samples/
scripts/
```

### Nguoi 2: Frontend / Docs / Assets

Nguoi 2 duoc sua/copy cac path:

```text
frontend/
docs/
eval/
samples/
scripts/
DEPLOY.md
WORKLOG.md
JOURNAL.md
Caddyfile.example
```

Nguoi 2 khong sua/copy:

```text
src/
alembic/
tests/
pyproject.toml
requirements.txt
```

Neu frontend can doi API contract, ghi lai endpoint/request/response can doi va bao
Nguoi 1 xu ly trong backend branch.

## Files Can Lock Truoc Khi Sua

Nhung file sau chi mot nguoi sua tai mot thoi diem:

```text
Dockerfile
docker-compose.yml
docker-compose.prod.yml
Makefile
README.md
.env.example
requirements.txt
pyproject.toml
src/main.py
src/config.py
src/api/routes.py
```

Quy tac:

- Truoc khi sua file trong danh sach tren, bao trong chat team: `LOCK <file>`.
- Sua xong va commit xong, bao: `UNLOCK <file>`.
- Neu da co nguoi lock, nguoi khac khong sua file do tren branch cua minh.

## Quy Trinh Lam Viec Hang Ngay

Truoc khi bat dau:

```bash
git switch main
git pull
git switch <branch-cua-minh>
git rebase main
```

Khi copy code, copy theo module nho, khong copy de ca repo.

Sau moi module:

```bash
git status --short
git diff --stat
```

Commit theo tung nhom thay doi:

```bash
git add <path-cu-the>
git commit -m "Import backend api routes"
```

## Thu Tu Merge Khuyen Nghi

1. Merge branch `import/backend-core`.
2. Rebase `import/frontend-docs` len `main`, sau do merge frontend/docs.
3. Tao branch `import/integration-runtime` de ghep Docker, Compose, Makefile,
   README, env, va entrypoint.
4. Chay full verification.

## Verification

Backend:

```bash
python -m pytest
python -m ruff check src tests
```

Frontend:

```bash
cd frontend
npm install
npm run build
```

Full stack sau khi integration:

```bash
docker compose up --build
```

Kiem tra:

```text
http://localhost:8000/health
http://localhost:8000/docs
http://localhost:5173
```

## Checklist Truoc Khi Tao PR

- Da dung branch rieng, khong commit tren `main`.
- Khong co `C2-App-083-main (2)/` trong staged files.
- Chi sua path minh own.
- File shared neu co sua thi da lock truoc.
- Da chay test/build phu hop voi phan minh lam.
- PR description ghi ro da copy module nao va con viec nao cho integration.
