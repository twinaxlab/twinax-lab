// The card that offers an update (main.rs, offer), drawn by the app over any page, a server's too. A = {text, buttons: [[label, what]]}
((A) => {
  document.getElementById("twinax-update")?.remove();
  if (!A || !document.body) return;
  const el = (tag, css, text) => { const e = document.createElement(tag); e.style.cssText = css; if (text) e.textContent = text; return e; };
  const box = el("div", "position:fixed;right:16px;bottom:16px;z-index:2147483000;max-width:380px;padding:14px 16px;border-radius:8px;background:#16323f;color:#fff;font:14px/1.45 inherit;font-family:inherit;box-shadow:0 8px 28px #0006;display:flex;flex-wrap:wrap;gap:10px;align-items:center");
  box.id = "twinax-update"; box.setAttribute("role", "status");
  box.append(el("span", "flex:1 1 100%;overflow-wrap:anywhere", A.text));
  A.buttons.forEach(([label, what], i) => {
    const b = el("button", `font:inherit;font-weight:600;height:32px;padding:0 14px;border-radius:6px;cursor:pointer;border:1px solid #6db4d6;background:${i ? "transparent" : "#6db4d6"};color:${i ? "#fff" : "#08161d"}`, label);
    b.type = "button"; b.onclick = () => { location.href = `twinax-window:${what}`; }; box.append(b);
  });
  document.body.append(box);
})
