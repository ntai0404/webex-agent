# Investigation Playbook

Use for read-only questions (`"tại sao"`, `"kiểm tra xem"`, `"ai tạo cuộc gọi"`, `"đối chiếu cấu trúc"`).

1. State the exact question and scope before reading.
2. Read the real source, state, or live MCP output directly (`webex_check_meetings`, `webex_search_messages`, `read_file`, etc.).
3. Do not mutate source code, data files, Git state, or Webex messages during an investigation.
4. Cite exact file paths, line numbers, timestamps (`+07:00`), or tool outputs for every factual claim; label inferences clearly as inferred.
5. If a check cannot run, report `BLOCKED` or `NOT_TESTED` with the exact gap rather than guessing.
