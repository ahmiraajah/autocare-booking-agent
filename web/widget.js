// The chat bubble for a website: <script src="https://YOUR-SITE/widget.js" data-agent="AGENT"></script>
(() => {
  const me = document.currentScript, agent = me?.dataset.agent; if (!agent) return;
  const start = () => {
    const button = document.createElement("button"), css = (e, s) => e.style.cssText = s; let frame = null; button.type = "button"; button.textContent = "Chat with us"; button.setAttribute("aria-expanded", "false");
    css(button, "position:fixed;right:20px;bottom:20px;z-index:2147483000;border:0;border-radius:24px;padding:13px 20px;font:600 16px system-ui,sans-serif;background:#a9b8ff;color:#14182e;cursor:pointer;box-shadow:0 4px 18px #0005");
    button.onclick = () => { if (!frame) { frame = document.createElement("iframe"); frame.src = new URL(`/c/${encodeURIComponent(agent)}`, me.src); frame.title = "Chat"; frame.allow = "microphone"; css(frame, "position:fixed;right:20px;bottom:80px;z-index:2147483000;width:min(400px,calc(100vw - 40px));height:min(620px,calc(100vh - 110px));border:0;border-radius:16px;box-shadow:0 8px 40px #0006"); frame.hidden = true; document.body.append(frame); }
      const open = frame.hidden; frame.hidden = !open; frame.style.display = open ? "block" : "none"; button.textContent = open ? "Close chat" : "Chat with us"; button.setAttribute("aria-expanded", open); };
    document.body.append(button);
  };
  document.body ? start() : addEventListener("DOMContentLoaded", start);
})();
