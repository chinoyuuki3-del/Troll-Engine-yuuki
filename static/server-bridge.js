(() => {
  "use strict";
  const api = "/api";
  const key = "troll_engine_python_device_id";
  const userId = (() => {
    let value = localStorage.getItem(key);
    if (!value) {
      value = (crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random()}`).replaceAll("-", "");
      localStorage.setItem(key, value);
    }
    return value;
  })();
  const request = async (path, options = {}) => {
    const response = await fetch(api + path, {
      ...options,
      headers: { "Content-Type": "application/json", "X-Troll-User": userId, ...(options.headers || {}) },
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(body.detail || body.error || "サーバーに接続できませんでした。");
    return body;
  };

  const escapeHtml = (text) => String(text || "").replace(/[&<>"']/g, char => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;" })[char]);
  const statusLabel = { voting:"投票中", development:"開発中", review:"確認待ち", admin_review:"管理者レビュー", published:"公開済み", returned:"差し戻し" };

  async function renderBoard() {
    const root = document.getElementById("tePythonBoard");
    if (!root) return;
    root.innerHTML = '<p class="tePyLoading">Pythonサーバーから開発ボードを読み込み中…</p>';
    try {
      const data = await request("/features");
      root.innerHTML = `<div class="tePyRule">${escapeHtml(data.review_rule)}</div><div class="tePyGrid">${data.items.map(item => `<article class="tePyCard"><div><span>${escapeHtml(item.category)}</span><b class="tePyStatus ${escapeHtml(item.status)}">${statusLabel[item.status] || item.status}</b></div><h3>${escapeHtml(item.title)}</h3><p>${escapeHtml(item.description)}</p><footer><strong>👍 ${item.votes || 0}</strong><small>確認OK ${item.approvals || 0} / 修正 ${item.changes_requested || 0}</small></footer><div class="tePyActions"><button data-vote="${escapeHtml(item.id)}">投票</button><button data-review="${escapeHtml(item.id)}">確認OK</button></div></article>`).join("")}</div>`;
      root.querySelectorAll("[data-vote]").forEach(button => button.addEventListener("click", async () => {
        try { await request(`/features/${button.dataset.vote}/vote`, { method:"POST" }); await renderBoard(); }
        catch (error) { alert(error.message); }
      }));
      root.querySelectorAll("[data-review]").forEach(button => button.addEventListener("click", async () => {
        try { await request(`/features/${button.dataset.review}/review`, { method:"POST", body:JSON.stringify({ approved:true, note:"画面で確認しました" }) }); await renderBoard(); }
        catch (error) { alert(error.message); }
      }));
    } catch (error) {
      root.innerHTML = `<p class="tePyError">${escapeHtml(error.message)}<br><small>Pythonサーバーが起動しているか確認してください。</small></p>`;
    }
  }

  function addBoard() {
    if (document.getElementById("tePythonMainTab")) return;
    const nav = document.querySelector("body > nav");
    if (!nav) return;
    const section = document.createElement("section");
    section.id = "tePythonMain";
    section.innerHTML = `<div class="tePyShell"><header><div><span>PYTHON SERVER</span><h2>開発ボード</h2><p>投票で選んだ機能を、確認してから管理者レビューへ送ります。</p></div><i>● 接続中</i></header><div id="tePythonBoard"></div></div>`;
    const main = document.querySelector("main");
    if (!main) return;
    main.appendChild(section);
    const button = document.createElement("button");
    button.id = "tePythonMainTab";
    button.type = "button";
    button.textContent = "🧪 開発";
    button.onclick = () => { window.showTab?.("tePythonMain", button); renderBoard(); };
    const plus = [...nav.querySelectorAll("button")].find(item => item.textContent.trim() === "追加+");
    plus ? nav.insertBefore(button, plus) : nav.appendChild(button);
    renderBoard();
  }

  function hideLegacyP2p() {
    document.querySelectorAll("button").forEach(button => {
      const text = button.textContent || "";
      const action = button.getAttribute("onclick") || "";
      if (/PeerJS|P2P|Gift Hub|🎁 Gift/.test(text) || /peerRoom/.test(action)) button.style.display = "none";
    });
  }

  function connectEvents() {
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    const socket = new WebSocket(`${scheme}://${location.host}/ws`);
    socket.addEventListener("message", () => renderBoard());
    socket.addEventListener("close", () => setTimeout(connectEvents, 3000));
  }

  function boot() { addBoard(); hideLegacyP2p(); connectEvents(); }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot, { once:true }); else boot();
  window.trollPython = { request, renderBoard, userId };
})();
