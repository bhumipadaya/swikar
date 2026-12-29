// Notices changes made from Claude or by a buyer, and shows them without a refresh.
(() => {
  let seen = null, dirty = false, last = location.href;
  const wrap = () => document.querySelector("main .wrap"), toast = document.getElementById("toast");
  const editing = () => dirty || document.querySelector("main form details[open], .split details[open], .big details[open]") || /^(INPUT|TEXTAREA)$/.test(document.activeElement?.tagName);
  document.addEventListener("input", () => { dirty = true; });
  const show = (p, stale) => {
    toast.textContent = "";
    const b = document.createElement("b"); b.textContent = p.by === "You" ? "Swikar" : p.by;
    toast.append(b, ` ${p.buyer}: ${p.what}`);
    if (stale) { const r = document.createElement("button"); r.className = "btn plain"; r.textContent = "Show changes"; r.onclick = () => location.reload(); toast.append(r); }
    toast.hidden = false; clearTimeout(show.t); if (!stale) show.t = setTimeout(() => { toast.hidden = true; }, 9000);
  };
  const tick = async () => {
    if (document.hidden) return;
    try {
      const r = await fetch("/app/pulse", { cache: "no-store" });
      if (!r.ok) throw 0;
      const p = await r.json(), live = document.getElementById("live");
      if (live) { live.textContent = "Live"; live.classList.remove("off"); }
      if (seen === null) { seen = p.v; return; }
      if (p.v === seen) return;
      const list = !!document.getElementById("live"), one = location.pathname.match(/^\/app\/invoices\/(\d+)$/);
      seen = p.v;
      if (!list && !(one && +one[1] === p.invoice)) { show(p); return; }
      if (!list && editing()) { show(p, true); return; }
      const old = new Map([...document.querySelectorAll(".entry")].map(e => [e.dataset.id, e.textContent]));
      const open = document.querySelector("#commands details")?.open;
      const page = await fetch(last, { cache: "no-store" });
      if (!page.ok) { show(p, true); return; }
      const next = new DOMParser().parseFromString(await page.text(), "text/html").querySelector("main .wrap");
      const box = document.getElementById("q"), typing = box && box === document.activeElement;
      wrap().replaceWith(next);
      if (box) { // Keep what's being typed in the search box.
        document.getElementById("q").replaceWith(box);
        if (typing) box.focus();
      }
      if (open) document.querySelector("#commands details").open = true;
      document.querySelectorAll(".entry").forEach(e => { if (old.get(e.dataset.id) !== e.textContent) e.classList.add("fresh"); });
      if (one) document.querySelector(".split")?.classList.add("fresh");
      show(p);
    } catch { const live = document.getElementById("live"); if (live) { live.textContent = "Reconnecting"; live.classList.add("off"); } }
  };
  tick(); setInterval(tick, 2500); document.addEventListener("visibilitychange", tick);
})();
