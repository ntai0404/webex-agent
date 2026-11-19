# Specific Agent Template & Webex Mapping Blueprint

Tài liệu này chuẩn hóa khuôn mẫu **Specific Agent** dùng chung cho nhiều domain agent (**Webex, X, GitHub, Browser, Coding, ERP**) dựa trên khảo sát trực tiếp `cursor/plugins/pstack` và cơ chế runtime thực tế của **Google Antigravity**, kèm bảng mapping triển khai cho workspace Webex Agent.

> **Phạm vi tài liệu:** Chỉ thiết kế chuẩn và lập mapping; **không** di chuyển file MCP, không sửa dữ liệu và không triển khai tính năng trong bước này.

---

## 1. Đối chiếu cơ chế thật trong `pstack` vs. Đề xuất cho Workspace của chúng ta

Nguồn đối chiếu thực tế từ `cursor/plugins/pstack` (`README.md`, `agents/poteto-agent.md`, `agents/comment-sicko.md`, `skills/poteto-mode/SKILL.md`, `skills/poteto-mode/playbooks/*.md`, `skills/principle-prove-it-works/SKILL.md`, `skills/show-me-your-work/SKILL.md`, `docs/guide/06-verify-and-ship.md`, `docs/harness/claude-code.md`).

| Trục thiết kế | Cơ chế có thật trong `pstack` (Cursor) | Đề xuất áp dụng cho Specific Agent Template (Antigravity) |
| :--- | :--- | :--- |
| **Điểm vào & điều phối (`mode`)** | `skills/poteto-mode/SKILL.md` là skill điều phối trung tâm (`disable-model-invocation: true`, giữ liên tục bằng Custom Mode `Alt+Enter`). Chứa: `Non-negotiables`, `Principles` (index 24 leaf `principle-*`), `Autonomy`, `Subagents`, `Writing the reply`, `Playbooks` router. | Tách làm 2 lớp rõ ràng cho Antigravity: **`AGENTS.md`** luôn nạp tự động (quy tắc bất biến + bảng routing + map thư mục) kết hợp **`.agents/skills/<agent>-mode/SKILL.md`** làm skill điều phối/mode kích hoạt theo yêu cầu. |
| **Vị trí `playbooks/`** | **Không** nằm ở root plugin; nằm lồng bên trong `skills/poteto-mode/playbooks/` (`23` file: `investigation.md`, `bug-fix.md`, `feature.md`, `refactoring.md`, `autonomous-run.md`, `orchestrate.md`, `session-pickup.md`, `pause-safely.md`, `opening-a-pr.md`, v.v.). Bước playbook được copy nguyên văn vào Todo list của chat gốc. | Đưa **`playbooks/` ra `.agents/playbooks/`** ngang hàng với `.agents/agents/` và `.agents/skills/` để mọi domain agent (Webex, GitHub, ERP…) dùng chung cấu trúc chuẩn, không bị khóa vào tên `poteto-mode`. |
| **Năng lực tái sử dụng (`skills/`)** | `skills/` ở root chứa 37+ skill rời (`principle-*` 24 nguyên tắc, `show-me-your-work`, `create-verification-skill`, `ketchup`, `how`, `why`, `recall`, `interrogate`, `swarm`, `arena`, `unslop`, `technical-writing`). Skill mode dẫn tới `../<name>/SKILL.md`. | Đặt tại **`.agents/skills/<skill-name>/SKILL.md`** theo đúng chuẩn Antigravity (`references/`, `scripts/`, `examples/`, `resources/`). Phân nhóm rõ: *domain skills* (VD: `webex-checkin`) và *cross-cutting skills* (`verify-evidence`, `decision-log`, `unslop-vn`). |
| **Định nghĩa Subagent (`agents/`)** | `agents/poteto-agent.md` (`is_background: true`) và `agents/comment-sicko.md`. Subagent **không tự chạy playbook**; parent chat giữ playbook/todolist và spawn delegate mới (`Fresh subagents by default`), chỉ `resume` khi giữ state đắt (checkout/process đang chạy). Delegate bắt buộc đọc `poteto-mode/SKILL.md` trước khi làm việc. | Đặt spec vai trò tại **`.agents/agents/<role>.md`** (VD: `coordinator.md`, `reader-verifier.md`, `worker-writer.md`). Trên Antigravity, coordinator đọc file `.agents/agents/<role>.md` để truyền vào `define_subagent` / `invoke_subagent` (hoặc `swarm`), luôn giữ nguyên nguyên tắc *fresh subagent by default* và *parent owns the plan/reply*. |
| **Session pickup & Pause safely** | Cặp playbook đối xứng:<br>• `playbooks/session-pickup.md`: đọc `agent-transcripts/` trong phạm vi workspace (cấm đọc chéo project khác), dựng lại state từ `git log`/`git diff`/todos, xác định resume point mà **không làm lại** bước đã xong, rồi verify claim kế thừa bằng `prove-it-works`.<br>• `playbooks/pause-safely.md`: dừng ở ranh giới an toàn, hủy subagent con, không làm thao tác bất hồi (PR/push), commit `wip:`, ghi resume note ra ngoài context (`/tmp/<slug>-resume.md` hoặc trỏ tới `show-me-your-work`). | Chuẩn hóa thành **`.agents/playbooks/session-pickup.md`** và **`.agents/playbooks/pause-safely.md`** gắn với thư mục **`context/handoffs/`** (lưu `<date>_<slug>-resume.md`) và **`<appDataDir>/brain/<conversation-id>/.system_generated/logs/transcript.jsonl`** của Antigravity. Bổ sung rule: với agent không sửa code (như Webex check-in), *Pause safely* chỉ ghi handoff markdown vào `context/handoffs/` chứ **không** tự commit Git hay gửi tin nhắn. |
| **Verification & Evidence** | • `principle-prove-it-works`: kiểm tra trực tiếp trên artifact thật (chạy lệnh, đọc giá trị thật, xem diff), cấm tin proxy / *"it compiles"* / self-report.<br>• `show-me-your-work`: nhật ký quyết định append-only dạng TSV (`ts`, `phase`, `decision`, `why`, `evidence`, `result`) tại `decisions.tsv` hoặc `.audit/<slug>.tsv`, có bước audit đối chiếu transcript & cross-model review.<br>• `create-verification-skill`: sinh `verify-<app>` với 5 mục chuẩn (`Launch`, `Doctor`, `Drive`, `Evidence`, `Cleanup`) + `features/` map. | Chuyển thành chuẩn bắt buộc ở **`.agents/playbooks/verify-and-evidence.md`** + **`records/decisions.tsv`** (append-only cho task dài/nhiều bước) + **`records/evidence/`** (ảnh/log/file tải về) + **`tests/`** (unit/smoke script deterministic). Mọi khẳng định "đã xử lý / hoạt động" phải đi kèm đường dẫn artifact hoặc output kiểm chứng trực tiếp. |
| **Tính năng đặc thù Cursor (không có sẵn 1:1)** | Cursor Custom Mode (`Alt+Enter`), `.cursor/rules/*.mdc`, `pstack-models.mdc` (`fable-5-2`/`opus-5-5`/`gemini-4-carbon`), Cursor Automations (`automations/benny/`), Bugbot, `AskQuestion` riêng, `Task` tool. *(Chính `docs/harness/claude-code.md` của `pstack` cũng phải map/skip các mục này).* | Dùng tương đương bản địa của Antigravity: `AGENTS.md` + `.agents/skills/` + `.agents/hooks.json` (tùy chọn), `ask_question`, `define_subagent`/`invoke_subagent`, `schedule` cron/timer (thay cho Cursor Automations khi cần), và model routing theo `Model` enum của `invoke_subagent` (`inherit`/`pro`/`flash`/`flash_lite`). |

---

## 2. Xác minh cơ chế Load Skill, Playbook & Context trên Antigravity

Căn cứ trực tiếp từ tài liệu nội bộ Antigravity (`~/.gemini/antigravity/builtin/skills/agy-customizations/SKILL.md` và `docs/{rules,skills,plugins,hooks,mcp_servers,json_configs}.md`) và kiểm chứng thực tế trên CLI `agy.exe`:

| Thành phần trong khuôn mẫu | Antigravity có tự động discover/load không? | Cơ chế thực tế & Giới hạn đã xác minh | Cách kết nối để chạy chuẩn trên Antigravity |
| :--- | :---: | :--- | :--- |
| **`AGENTS.md`** (và `GEMINI.md`, `.agents/rules/*.md`) | **Có (Always-on)** | Quét từ CWD ngược lên repo root; deduplicate theo realpath. Giới hạn **`24,000` bytes/file** và tổng rules budget **`20,000` tokens** (`rules.md`). Hỗ trợ cú pháp include `@[label](path)`. | Giữ `AGENTS.md` gọn (`< 6–8 KB`): chứa vai trò, bất biến an toàn, bảng router tới `.agents/playbooks/` và chỉ dẫn đọc `context/` theo nhu cầu (hoặc `@[...]` cho file context nhỏ cố định). |
| **`.agents/skills/<name>/SKILL.md`** | **Có (Progressive Disclosure)** | Tự quét 1 cấp dưới `.agents/skills/` (và qua `.agents/skills.json`). Chỉ nạp `name` + `description` vào prompt; agent chỉ đọc full `SKILL.md` khi kích hoạt (`skills.md`). Hỗ trợ `references/`, `scripts/`, `examples/`, `resources/`. | Đặt năng lực chuyên biệt vào `.agents/skills/<skill>/SKILL.md`. Có thể tạo 1 skill điều phối `.agents/skills/<domain>-mode/SKILL.md` để hoạt động tương tự `/poteto-mode`. |
| **`.agents/playbooks/*.md`** | **Không tự động** | `agy-customizations` không có discovery root cho `playbooks/`. | Tham chiếu tường minh trong `AGENTS.md` (bảng Task → Playbook) hoặc link trực tiếp từ `SKILL.md` / `references/` để agent đọc nguyên văn các bước vào checklist khi nhận task khớp loại. |
| **`.agents/agents/*.md`** | **Không tự động** | Lệnh `agy.exe agent` hiện trả rỗng; Antigravity IDE không tự mount file `.agents/agents/*.md` thành native subagent type. | Coordinator đọc `.agents/agents/<role>.md` và truyền nội dung làm `SystemPrompt` cho `define_subagent`, hoặc nhúng vào `Prompt` của `invoke_subagent(TypeName="self" / "research" / "browser")`. |
| **`context/*.md`** | **Không tự động** (trừ khi include) | Không nằm trong discovery root mặc định để tránh tràn context window. | 2 chế độ: **(a)** Static small context: include bằng `@[label](context/...)` trong `AGENTS.md` nếu thật sự cần mọi lượt; **(b)** On-demand context (khuyên dùng): khai báo mục lục trong `AGENTS.md` để agent `read_file` đúng file cần thiết. |
| **`tools/` & MCP** | **Qua `mcp_config.json`** | Đọc từ `~/.gemini/config/mcp_config.json` hoặc plugin `mcp_config.json` (`mcp_servers.md`). Tool của MCP được nạp lazy schema tại `~/.gemini/antigravity/mcp/<server>/`. | Đặt source MCP/CLI adapter trong `tools/mcp/` & `tools/cli/`, khai báo đường dẫn rõ trong `mcp_config.json`. |
| **Hooks (`.agents/hooks.json`)** | **Có (Nếu cấu hình)** | Hỗ trợ `SessionStart`, `PreToolUse`, `PostToolUse`, `PreInvocation`, `PostInvocation`, `Stop` (`type: "command"`, chạy đồng bộ qua stdin/stdout JSON). | Tùy chọn nâng cao: dùng `PreToolUse` để chặn gửi tin nhắn / ghi ngoài phạm vi khi triển khai chế độ tự động cao. |

---

## 3. Khuôn mẫu Specific Agent Thống Nhất (Multi-Domain)

Cấu trúc thư mục chuẩn dùng chung cho mọi Specific Agent (**Webex, X, GitHub, Browser, Coding, ERP Agent**):

```text
<agent-workspace>/
├── AGENTS.md                        # Always-on contract: vai trò, bất biến, router playbook, bản đồ workspace
├── README.md                        # Hướng dẫn cài đặt, chạy tool, verify cho con người & CI
├── .gitignore                       # Bỏ qua .local/, .env, cache, secret, dữ liệu tạm
├── .env.example                     # Khai báo biến môi trường mẫu (không chứa secret thật)
│
├── .agents/                         # Lớp điều phối & năng lực agent (Antigravity native + extensions)
│   ├── agents/                      # Spec vai trò subagent (đọc để truyền vào define_subagent/invoke_subagent)
│   │   ├── coordinator.md           # Giữ playbook, phân rã task, review kết quả delegate
│   │   ├── investigator.md          # Chỉ đọc: rà soát source/log/API, không sửa file
│   │   └── verifier.md              # Kiểm chứng độc lập trên artifact thật (prove-it-works)
│   ├── skills/                      # Năng lực tái sử dụng (Antigravity auto-discover SKILL.md)
│   │   ├── <domain>-mode/SKILL.md   # Skill điều phối chính kiểu poteto-mode (tùy chọn)
│   │   └── <capability>/SKILL.md    # Skill tác vụ cụ thể (VD: webex-checkin, verify-<app>, decision-log)
│   └── playbooks/                   # Quy trình chuẩn từng loại nhiệm vụ (link từ AGENTS.md / SKILL.md)
│       ├── investigation.md         # Đọc hiểu / audit chỉ đọc, không sửa state
│       ├── execute-action.md        # Tác vụ có ghi/gửi có cổng xác nhận an toàn
│       ├── verify-and-evidence.md   # Quy chuẩn chứng minh kết quả & trích xuất bằng chứng
│       ├── session-pickup.md        # Tiếp quản phiên trước từ transcript + context/handoffs/
│       └── pause-safely.md          # Dừng sạch tại ranh giới an toàn, ghi resume note
│
├── context/                         # Ngữ cảnh domain tĩnh & trạng thái tiếp quản phiên
│   ├── domain-overview.md           # Hệ thống, môi trường (UAT/LIVE/Prod), URL, phân biệt khái niệm
│   ├── directory.md                 # Danh bạ đối tượng (room ID, repo, account handle, ERP module)
│   ├── datasets/                    # File dữ liệu tham chiếu chuẩn (CSV, XLSX, PDF, schema)
│   └── handoffs/                    # Resume notes chuẩn hóa cho session-pickup / pause-safely
│
├── tools/                           # Công cụ thực thi do agent & con người gọi
│   ├── mcp/                         # MCP servers chính (stdio/HTTP) + docs tool
│   ├── cli/                         # Script/CLI fallback hoặc automation độc lập
│   └── legacy/                      # Adapter/script cũ giữ tham khảo có kiểm soát (kèm manifest)
│
├── records/                         # Đầu ra quan sát, bằng chứng & lịch sử làm việc
│   ├── decisions.tsv                # Decision trail append-only (học từ show-me-your-work)
│   ├── transcripts/                 # Lịch sử hội thoại/kênh đã trích xuất (logs rooms/threads)
│   ├── reports/                     # Báo cáo phân tích, audit tổng hợp
│   └── evidence/                    # Ảnh chụp, file đính kèm đã giải mã dùng làm bằng chứng
│
├── tests/                           # Kiểm thử tự động (unit, contract, smoke verification)
├── docs/                            # Tài liệu kiến trúc, ADR, cleanup reports, template specs
└── .local/                          # Dữ liệu local không commit (gitignored: downloads thô, profiles, tmp, cache)
```

### 3.1. Khả năng tổng quát hóa cho 6 loại Specific Agent

| Domain Agent | `context/` chứa gì? | `tools/mcp/` & `tools/cli/` | `.agents/skills/` đặc trưng | `records/evidence/` & Verification | `.local/` |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Webex Agent** | Rooms/DMs, người liên hệ, UAT vs LIVE URLs, `handoffs/` | `webex_web_mcp.py` (CDP), REST fallback CLI | `webex-checkin`, `webex-support-draft` | `transcripts/`, decrypted `.png/.docx/.pdf` | `downloads/`, `profiles/`, `tmp/` |
| **X (Twitter) Agent** | Handles theo dõi, danh sách list, tone/voice guide, `handoffs/` | X CDP/API MCP, thread fetcher CLI | `x-monitor`, `x-thread-draft` | Post snapshots, media, engagement CSV | Browser session, rate-limit cache |
| **GitHub Agent** | Repo map, branch policy, CI workflows, reviewers, `handoffs/` | `gh` CLI wrapper, GitHub MCP | `pr-babysit`, `pr-ship`, `blast-radius` | PR diffs, CI run logs, `decisions.tsv` | Worktrees tạm, build cache |
| **Browser Agent** | Target app URLs, test accounts (non-secret), selectors, `handoffs/` | `browse_open` / Playwright CDP MCP | `verify-<app>`, `visual-parity` | Screenshots before/after, DOM/network trace | `chromium-profile/`, downloads |
| **Coding Agent** | Architecture invariants, module boundaries, `handoffs/` | LSP/build/test runners, linter CLI | `tdd`, `architect`, `interrogate`, `unslop` | `pytest`/build output, benchmark logs | `.venv/`, `.pytest_cache/`, build |
| **ERP Agent** | Phân hệ (Kế toán/Kho/NS), mã chứng từ, môi trường UAT/Prod | ERP API/DB read-only MCP, Playwright ERP driver | `erp-reconcile`, `erp-uat-verify` | Bảng đối chiếu số liệu, PDF chứng từ UAT | Export CSV tạm, session cookies |

---

## 4. Mapping Source Webex Hiện Tại sang Khuôn Mẫu Chung

Căn cứ trực tiếp từ cấu trúc workspace Webex Agent:

### 4.1. Bảng mapping chi tiết từ cấu trúc cũ → đích chuẩn

| Nguồn trước chuẩn hóa | Số lượng / Dung lượng thực tế | Đích trong khuôn mẫu mới | Hành động khi tái cấu trúc (ở bước sau) |
| :--- | :--- | :--- | :--- |
| `AGENTS.md` | 1 file | `AGENTS.md` (giữ ở root) | Cập nhật bảng đường dẫn mới (`tools/`, `context/`, `records/`, `.local/`), bổ sung router tới `.agents/playbooks/`. |
| `.agents/skills/webex-checkin/SKILL.md` | 1 file | `.agents/skills/webex-checkin/SKILL.md` | Giữ vị trí; cập nhật đường dẫn tải file/evidence sang `records/evidence/` hoặc `.local/downloads/`. |
| *(Mới — học từ `pstack`)* | — | `.agents/agents/{coordinator,investigator,verifier}.md` | Tạo mới 3 role spec ngắn gọn chuẩn Antigravity. |
| *(Mới — học từ `pstack`)* | — | `.agents/playbooks/{investigation,checkin,verify-and-evidence,session-pickup,pause-safely}.md` | Tạo mới các playbook chuẩn hóa quy trình Webex & handoff. |
| Thông tin trong `AGENTS.md` (rooms, UAT vs LIVE, rule dự án) + báo cáo bàn giao | Tách từ `AGENTS.md` | `context/domain-overview.md`, `context/directory.md`, `context/handoffs/` | Tách dữ liệu domain/room ID ra khỏi `AGENTS.md` vào `context/` để `AGENTS.md` luôn nhẹ. |
| `data/` (`HTQ_kho_thu_quy.csv`, `sheet1.csv`, `sheet2.csv`, `test_logs.csv`, `LA5667_flowpaper_119p.pdf`, `doc_temp_4_task/`) | 7 files / `5.48 MB` | `context/datasets/` | Di chuyển sang `context/datasets/` (dữ liệu tham chiếu domain). |
| `mcp/webex_web_mcp.py`, `mcp/README.md` | 2 files (+ `__pycache__`) | `tools/mcp/webex_web_mcp.py`, `tools/mcp/README.md` | **Không chuyển trong bước khảo sát này.** Khi tái cấu trúc: chuyển sang `tools/mcp/`, cập nhật `DEFAULT_DOWNLOAD_DIR`, sửa `~/.gemini/config/mcp_config.json`, sửa `tests/test_webex_web_mcp.py` và reload MCP trên IDE. |
| `scripts/webex/` (`audit_webex_today.py`, `check_meetings.py`, `get_webex_messages.py`, `send_webex_message.py`...) | 11 files / `0.03 MB` | `tools/cli/` | Chuyển các script REST fallback dùng được sang `tools/cli/`, giữ tương thích `.env` ở root. |
| `scripts/auth_legacy/` (12 files) & `scripts/archive/` (69 files gồm 11 `webex_oneoff/`) | 81 files / `0.25 MB` | `tools/legacy/auth/` & `tools/legacy/archive/` | Gom chung dưới `tools/legacy/` kèm `MANIFEST.md`; khuyến nghị user xóa riêng `debug_login.py` & `chrome_stealer.py` trước baseline. |
| `logs/rooms/` (17 files) | 17 files / `0.15 MB` | `records/transcripts/` | Chuyển lịch sử phòng/DM (`log_*.md`) sang `records/transcripts/`. |
| `logs/analysis/` (15 files) | 15 files / `0.34 MB` | `records/reports/` | Chuyển các báo cáo phân tích/audit sang `records/reports/`. |
| `logs/legacy_evidence/` (98 files từ `tmp/` cũ) | 98 files / `7.93 MB` | `records/evidence/legacy_2026Q3/` | Giữ nguyên vẹn bằng chứng nghiệp vụ (`HTQ_mau_bieu_test_results.docx`, `pdfs/`, `htq_images/`). |
| `downloads/webex_mcp/` (`08374200_b07a4321-...PNG`) | 1 file / `0.08 MB` | `records/evidence/webex_mcp/` (hoặc `.local/downloads/webex_mcp/`) | Chốt quy ước: file tải để kiểm tra tức thời vào `.local/downloads/webex_mcp/`, file dùng làm bằng chứng báo cáo giữ trong `records/evidence/`. |
| *(Mới — học từ `pstack`)* | — | `records/decisions.tsv` | Thêm file TSV append-only cho các đợt audit/check-in dài. |
| `tests/test_webex_web_mcp.py` | 1 test file (+ `__pycache__`) | `tests/test_webex_web_mcp.py` | Giữ ở `tests/`; cập nhật `sys.path` từ `mcp/` → `tools/mcp/` khi dời MCP. |
| `README.md`, `LEGACY_CLEANUP_REPORT.md`, `SPECIFIC_AGENT_TEMPLATE.md` | 3 files | `README.md` (root), `docs/` (`LEGACY_CLEANUP_REPORT.md`, `SPECIFIC_AGENT_TEMPLATE.md`) | `README.md` ở root; các tài liệu kiến trúc & báo cáo dọn về `docs/`. |
| `downloads/` cũ (226 files, `969.11 MB` gồm `webex_archive_scan/` `943.05 MB`), `bot_profile/` (`205.29 MB`), `tmp/` (`0` files) | 1,175 files / `1,174.40 MB` | `.local/downloads/`, `.local/bot_profile/`, `.local/tmp/` (đều gitignored) | Tách toàn bộ file nặng/local runtime khỏi cây source chính; giữ nguyên dữ liệu để user quyết định lọc/xóa dung lượng sau. |
| `.env`, `.env.example`, `.gitignore`, `requirements-webex.txt` | 4 files | Root (`<agent-workspace>/`) | Giữ ở root; cập nhật `.gitignore` để bỏ qua `.local/` thay cho danh sách rời rạc cũ. |

### 4.2. Các điểm bắt buộc kiểm soát khi chuyển sang bước tái cấu trúc thực tế

1. **Giữ liên kết MCP toàn cục không gãy:** Khi dời `mcp/webex_web_mcp.py` → `tools/mcp/webex_web_mcp.py` ở bước sau, bắt buộc sửa cùng lúc:
   - `~/.gemini/config/mcp_config.json` (`args` trỏ `tools/mcp/webex_web_mcp.py`)
   - `DEFAULT_DOWNLOAD_DIR` trong `webex_web_mcp.py` (cập nhật `parents[2]` trỏ đúng `.local/downloads/webex_mcp` hoặc `records/evidence/webex_mcp`)
   - `tests/test_webex_web_mcp.py` (cập nhật `sys.path` và assertion `DEFAULT_DOWNLOAD_DIR`)
   - Reload lại IDE để host tiến trình MCP nhận đường dẫn mới.
2. **Không động vào các thư mục ngoài workspace và `.local/`:** Tiếp tục giữ nguyên trạng thái cho tới khi user xác nhận xử lý riêng.
3. **Chốt danh sách Git rename sạch:** Hoàn tất tái cấu trúc thư mục theo blueprint này trước khi tạo Git baseline commit cho kiến trúc mới.
