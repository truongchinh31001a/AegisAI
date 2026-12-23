"""Self-contained demo page; model output is always rendered as plain text."""

DEMO_HTML = """<!doctype html>
<html lang="vi">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>AegisAI · Demo hỏi đáp</title>
  <style>
    :root { color-scheme: light dark; font-family: system-ui, sans-serif; }
    body { max-width: 760px; margin: 3rem auto; padding: 0 1.25rem; line-height: 1.6; }
    h1 { margin-bottom: .25rem; }
    .notice { border-left: 4px solid #d18b18; padding: .8rem 1rem; background: #a8751018; }
    textarea { box-sizing: border-box; width: 100%; padding: .8rem; font: inherit; }
    button { padding: .6rem 1.3rem; margin-top: .8rem; font: inherit; cursor: pointer; }
    pre { white-space: pre-wrap; overflow-wrap: anywhere; font: inherit; }
    #status, #metadata { opacity: .8; }
  </style>
</head>
<body>
  <h1>AegisAI · Demo hỏi đáp</h1>
  <p>Nền tảng AI có kiểm thử và thực nghiệm.</p>
  <p class="notice">Chưa production-ready. Câu trả lời chưa được xác minh và có thể sai
    thông tin, số liệu. Lượt 03 còn lỗi nghiệp vụ; lần chạy guard mới bị TimeoutError;
    chưa có nghiệm thu held-out.</p>
  <p>Demo sinh văn bản bằng Ollama đã cấu hình. Chưa kết nối RAG, dữ liệu BNPL hoặc công cụ.
    Chỉ dùng cục bộ với câu hỏi thử nghiệm, không nhập dữ liệu nhạy cảm.</p>
  <form id="ask-form">
    <label for="question">Câu hỏi (tối đa 4.000 ký tự)</label>
    <textarea id="question" name="question" rows="5" maxlength="4000" required
      placeholder="Ví dụ: Phân biệt kiểm thử và nghiệm thu AI."></textarea>
    <button id="submit" type="submit" disabled>Gửi câu hỏi</button>
    <button id="check-ready" type="button">Kiểm tra lại mô hình</button>
  </form>
  <p id="status" role="status" aria-live="polite">Đang kiểm tra mô hình…</p>
  <section aria-labelledby="answer-title">
    <h2 id="answer-title">Câu trả lời · Chưa xác minh</h2>
    <pre id="answer" aria-live="polite"></pre>
    <p id="metadata"></p>
  </section>
  <p><a href="/docs">Tài liệu API</a> · <a href="/health">Liveness</a> ·
    <a href="/ready">Model readiness</a></p>
  <script>
    const form = document.getElementById('ask-form');
    const submit = document.getElementById('submit');
    const status = document.getElementById('status');
    const answer = document.getElementById('answer');
    const metadata = document.getElementById('metadata');
    const checkButton = document.getElementById('check-ready');
    let modelReady = false;
    let busy = false;
    let readinessTimer;
    const errorMessages = {
      PROVIDER_UNAVAILABLE: 'Mô hình chưa sẵn sàng. Kiểm tra kết nối và thử lại sau.',
      TIMEOUT: 'Mô hình phản hồi quá lâu. Bạn có thể gửi lại câu hỏi.'
    };
    async function checkReady(manual = false) {
      clearTimeout(readinessTimer);
      if (busy) return;
      checkButton.disabled = true;
      submit.disabled = true;
      const wasReady = modelReady;
      try {
        const response = await fetch('/ready', { signal: AbortSignal.timeout(10000) });
        const data = await response.json();
        modelReady = response.ok && data.status === 'ready';
        if (manual || !modelReady || !wasReady) {
          status.textContent = modelReady ? 'Mô hình sẵn sàng cho demo.' :
            'Mô hình chưa sẵn sàng: ' + data.status +
            (data.error_code ? ' (' + data.error_code + ')' : '') +
            (data.status === 'unsupported_provider' ? '. Demo này chỉ hỗ trợ Ollama.' :
              '. API đang tự kiểm tra và warm-up lại; bạn có thể soạn câu hỏi trong lúc chờ.');
        }
      } catch {
        modelReady = false;
        status.textContent = 'Không kết nối được API. Đang tự kiểm tra lại kết nối.';
      } finally {
        submit.disabled = busy || !modelReady;
        checkButton.disabled = busy;
        readinessTimer = setTimeout(checkReady, modelReady ? 15000 : 3000);
      }
    }
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const question = document.getElementById('question').value.trim();
      if (!question) { status.textContent = 'Vui lòng nhập câu hỏi.'; return; }
      if (busy || !modelReady) return;
      clearTimeout(readinessTimer);
      busy = true;
      submit.disabled = true;
      checkButton.disabled = true;
      answer.textContent = '';
      metadata.textContent = '';
      status.textContent = 'Đang tạo câu trả lời…';
      try {
        const response = await fetch('/ask', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ question }), signal: AbortSignal.timeout(100000)
        });
        const data = await response.json();
        if (!response.ok) {
          const code = data.error?.code;
          if (code === 'PROVIDER_UNAVAILABLE') modelReady = false;
          status.textContent = errorMessages[code] ||
            ('Không tạo được câu trả lời: ' + (code || response.status) +
              '. Có thể thử lại sau.');
          return;
        }
        answer.textContent = data.answer;
        metadata.textContent = data.provider + ' · ' + data.model +
          ' · Tổng token: ' + (data.usage.total_tokens ?? 'chưa đo');
        status.textContent = data.notice;
      } catch {
        status.textContent = 'Mất kết nối hoặc hết thời gian chờ. Hãy thử lại sau.';
      } finally {
        busy = false;
        submit.disabled = !modelReady;
        checkButton.disabled = false;
        readinessTimer = setTimeout(checkReady, modelReady ? 15000 : 3000);
      }
    });
    checkButton.addEventListener('click', () => checkReady(true));
    checkReady();
  </script>
</body>
</html>
"""
