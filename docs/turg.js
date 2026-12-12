/* Havo ifloslanishining meteorologik sharoitlari prognozi — turg'unlik toifalari kartasi (3 kun), animatsiya, rasmiy matn, oqlanish.
   Ma'lumot: turg_daily jadvali va storage maps/turg/latest/ (v81/turg_daily.py har kuni NMSH dan keyin yozadi). */
(() => {
  "use strict";
  const C = window.TAQ_CONFIG;
  if (!C || !C.SUPABASE_URL) return;
  const PUB = `${C.SUPABASE_URL}/storage/v1/object/public/maps/turg/latest`;
  const OY = ["yanvar", "fevral", "mart", "aprel", "may", "iyun", "iyul", "avgust", "sentabr", "oktabr", "noyabr", "dekabr"];
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const dlab = (iso) => { const d = new Date(iso + "T00:00:00"); return `${d.getDate()}-${OY[d.getMonth()]}`; };
  const pct = (a, n) => (n ? `${Math.round((100 * a) / n)}%` : "—");

  const st = document.createElement("style");
  st.textContent = `
    #turg-card .tg-tabs{display:flex;flex-wrap:wrap;gap:8px;margin:4px 0 12px}
    #turg-card .tg-tabs button{font:600 13px Inter,sans-serif;padding:7px 14px;border-radius:999px;border:1px solid var(--line);
      background:transparent;color:inherit;cursor:pointer}
    #turg-card .tg-tabs button.on{background:#1c2633;color:#fff;border-color:#1c2633}
    #turg-card .tg-view{border:1px solid var(--line);border-radius:12px;overflow:hidden;background:#fff}
    #turg-card .tg-view img,#turg-card .tg-view video{display:block;width:100%;height:auto}
    #turg-card .tg-matn{margin-top:14px;line-height:1.6}
    #turg-card .tg-matn h3{font:700 15px Inter,sans-serif;margin:0 0 8px}
    #turg-card .tg-matn p{margin:0 0 8px}
    #turg-card .tg-ver{margin-top:14px}
    #turg-card .tg-ver h3{font:700 14px Inter,sans-serif;margin:0 0 6px}
    #turg-card table{border-collapse:collapse;width:100%;font-size:13px}
    #turg-card th,#turg-card td{padding:6px 8px;border-bottom:1px solid var(--line);text-align:right}
    #turg-card th:first-child,#turg-card td:first-child{text-align:left}
    #turg-card .tg-old{color:#b45309;font-size:13px;margin:6px 0 0}
    #turg-card .tg-dl{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px}
    #turg-card .tg-dl a{font:600 13px Inter,sans-serif;padding:7px 14px;border-radius:8px;border:1px solid var(--line);
      color:inherit;text-decoration:none}
    #turg-card .tg-dl a:hover{background:rgba(0,0,0,.04)}`;
  document.head.appendChild(st);

  const card = document.createElement("section");
  card.className = "card wide"; card.id = "turg-card";
  card.innerHTML = `
    <div class="card-head"><div>
      <h2>Havo ifloslanishining meteorologik sharoitlari prognozi</h2>
      <p class="muted" id="tg-sub">O'zbekiston, 3 kun</p>
    </div></div>
    <div class="tg-tabs" id="tg-tabs"></div>
    <div class="tg-view" id="tg-view">Yuklanmoqda…</div>
    <div class="tg-dl" id="tg-dl"></div>
    <div class="tg-matn" id="tg-matn"></div>
    <div class="tg-ver" id="tg-ver"></div>`;
  const anchor = document.getElementById("nmsh-card") || document.getElementById("explain-card");
  if (anchor) anchor.after(card); else (document.querySelector("main") || document.body).appendChild(card);

  let ver = "", meta = null;
  // Supabase storage: ?download=nom — fayl brauzerda ochilmay, yuklab olinadi (boshqa domendan ham ishlaydi)
  const dl = (fayl, nom) => `${PUB}/${fayl}?download=${encodeURIComponent(nom)}`;
  function ochish(e) {                                   // Telegram mini ilovasida yuklash tashqi brauzer orqali
    const w = window.Telegram && Telegram.WebApp;
    if (w && w.initData) { e.preventDefault(); w.openLink(e.currentTarget.href); }
  }
  function yuklash(kind, i) {
    if (!meta) return;
    const box = document.getElementById("tg-dl"), d = meta.kunlar, oraliq = `${d[0]}_${d[d.length - 1]}`;
    const k = [];
    if (kind === "k") k.push([`karta_${i}.png`, `meteo_sharoit_${d[i - 1]}.png`, `${dlab(d[i - 1])} kartasi (PNG)`]);
    if (meta.animatsiya) k.push(["animatsiya.mp4", `meteo_sharoit_${oraliq}.mp4`, "Animatsiya (MP4)"]);
    box.innerHTML = `<span class="muted small" style="align-self:center">Yuklab olish:</span>` +
      k.map(([f, n, t]) => `<a href="${dl(f, n)}" download="${esc(n)}">${esc(t)}</a>`).join("");
    for (const a of box.querySelectorAll("a")) a.onclick = ochish;
  }
  function show(kind, i) {
    yuklash(kind, i);
    const v = document.getElementById("tg-view");
    for (const b of document.querySelectorAll("#tg-tabs button")) b.classList.toggle("on", b.dataset.k === `${kind}${i ?? ""}`);
    if (kind === "a") {
      v.innerHTML = `<video controls autoplay muted loop playsinline preload="metadata" src="${PUB}/animatsiya.mp4?d=${encodeURIComponent(ver)}"></video>`;
    } else {
      const u = `${PUB}/karta_${i}.png?d=${encodeURIComponent(ver)}`;
      v.innerHTML = `<a href="${u}" target="_blank" rel="noopener"><img src="${u}" alt="Meteorologik sharoitlar kartasi"></a>`;
    }
  }

  async function q(params) {
    const u = new URL(`${C.SUPABASE_URL}/rest/v1/turg_daily`);
    for (const [k, v] of params) u.searchParams.append(k, v);
    const r = await fetch(u, { headers: { apikey: C.SUPABASE_KEY } });
    if (!r.ok) throw new Error(`turg_daily: ${r.status}`);
    return r.json();
  }

  async function oqlanish() {
    const box = document.getElementById("tg-ver");
    const dan = new Date(Date.now() - 30 * 864e5).toISOString().slice(0, 10);
    const qator = [], ishonch = { 1: [0, 0], 2: [0, 0], 3: [0, 0], 4: [0, 0] };
    for (const L of [1, 2, 3]) {
      const r = await q([["select", "toifa,obs_rek1,ok_toifa_rek,ok_toifa_nisbiy,ok_nmsh"], ["obs_pm25", "not.is.null"],
                         ["lead_days", `eq.${L}`], ["target_date", `gte.${dan}`], ["limit", "1000"]]);
      if (!r.length) continue;
      const s = (k) => r.filter((x) => x[k] === true).length, n = (k) => r.filter((x) => x[k] !== null).length;
      qator.push(`<tr><td>${L}-kun</td><td>${r.length}</td><td>${pct(s("ok_toifa_rek"), n("ok_toifa_rek"))}</td>
        <td>${pct(s("ok_toifa_nisbiy"), n("ok_toifa_nisbiy"))}</td><td>${pct(s("ok_nmsh"), n("ok_nmsh"))}</td></tr>`);
      if (L === 1) for (const x of r) if (x.toifa) { ishonch[x.toifa][1]++; if (x.obs_rek1) ishonch[x.toifa][0]++; }
    }
    if (!qator.length) { box.innerHTML = `<p class="muted small">Oqlanish: tekshirilgan prognozlar hali yo'q.</p>`; return; }
    const T = ["I", "II", "III", "IV"];
    box.innerHTML = `<h3>Prognozlarning oqlanishi (oxirgi 30 kun, barcha hududlar)</h3>
      <table><thead><tr><th>Prognoz muddati</th><th>Hudud-kun</th><th>Toifa (REK)</th><th>Toifa (nisbiy)</th><th>NMSH</th></tr></thead>
      <tbody>${qator.join("")}</tbody></table>
      <table style="margin-top:10px"><thead><tr><th>Toifa (1-kun)</th>${T.map((t) => `<th>${t}</th>`).join("")}</tr></thead>
      <tbody><tr><td>REK oshgan kunlar ulushi</td>${[1, 2, 3, 4].map((k) => `<td>${pct(...ishonch[k])}
        <span class="muted">(${ishonch[k][1]})</span></td>`).join("")}</tr></tbody></table>`;
  }

  async function load() {
    try {
      const m = await fetch(`${PUB}/meta.json?t=${Date.now()}`).then((r) => (r.ok ? r.json() : null));
      meta = m;
      if (!m) { document.getElementById("tg-view").textContent = "Prognoz hali tayyor emas."; return; }
      ver = m.issue_date + m.yaratildi;
      document.getElementById("tg-sub").textContent = `O'zbekiston · baho: ${dlab(m.issue_date)}, ${m.yaratildi.slice(11, 16)}`;
      const tabs = document.getElementById("tg-tabs");
      tabs.innerHTML = m.kunlar.slice(0, m.kartalar).map((d, i) => `<button data-k="k${i + 1}">${dlab(d)}</button>`).join("") +
        (m.animatsiya ? `<button data-k="a">Animatsiya</button>` : "");
      for (const b of tabs.querySelectorAll("button"))
        b.onclick = () => (b.dataset.k === "a" ? show("a") : show("k", +b.dataset.k.slice(1)));
      if (m.kartalar) show("k", 1);
      const eski = m.issue_date < new Date(Date.now() - 864e5).toISOString().slice(0, 10)
        ? `<p class="tg-old">Prognoz yangilanmagan — ko'rsatilgan baho ${esc(dlab(m.issue_date))} ga tegishli.</p>` : "";
      document.getElementById("tg-matn").innerHTML =
        `<h3>${esc(m.sarlavha)}</h3>${(m.matn || []).map((p) => `<p>${esc(p)}</p>`).join("")}${eski}`;
      await oqlanish();
    } catch (e) {
      console.warn("turg", e); document.getElementById("tg-view").textContent = "Prognozni yuklab bo'lmadi.";
    }
  }
  load();
  setInterval(load, 30 * 60e3);
})();
