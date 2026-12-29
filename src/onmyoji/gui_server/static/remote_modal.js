/**
 * Shiranui 手机远程遥控配对弹窗模块。
 */
(() => {
  function create(ctx) {
    const {
      $,
      TOKEN_KEY,
      apiFetch,
      connectSSE,
      escapeHtml,
      openModal,
      showToast,
      state,
    } = ctx;

  // ------------------------------------------------------------------
  // 手机远程遥控配对弹窗
  // ------------------------------------------------------------------
  let tunnelPollTimer = null;

  function stopTunnelPoll() {
    if (tunnelPollTimer) {
      clearTimeout(tunnelPollTimer);
      tunnelPollTimer = null;
    }
  }

  function scheduleTunnelPoll() {
    stopTunnelPoll();
    const modal = $("#modal-remote");
    if (!modal || modal.classList.contains("hidden")) return;
    tunnelPollTimer = setTimeout(async () => {
      if (!modal || modal.classList.contains("hidden")) return;
      try {
        const nextInfo = await apiFetch("/api/pairing");
        renderRemoteModalContent(nextInfo);
      } catch {}
    }, 900);
  }

  function renderRemoteModalContent(info) {
    const body = $("#remote-pairing-body");
    const tunnel = info.tunnel || {};
    const tStatus = tunnel.status || "stopped";
    const tRunning = Boolean(tunnel.running);
    const tStarting = tStatus === "starting";

    if (tStarting) scheduleTunnelPoll();
    else stopTunnelPoll();

    let tunnelBadgeText = "未开启";
    let tunnelBadgeClass = "";
    let tunnelSub = "";
    let tunnelBtnHtml = `<button id="btn-tunnel-start" class="primary-pill sm">开启公网隧道</button>`;

    if (tRunning) {
      tunnelBadgeText = "已就绪";
      tunnelBadgeClass = "ok";
      tunnelBtnHtml = `<button id="btn-tunnel-stop" class="glass-btn sm danger">关闭公网隧道</button>`;
    } else if (tStarting) {
      tunnelBadgeText = "连接中...";
      tunnelBadgeClass = "warn";
      tunnelSub = "正在建立公网隧道...";
      tunnelBtnHtml = `<button id="btn-tunnel-stop" class="glass-btn sm danger">取消</button>`;
    } else if (tStatus === "error") {
      tunnelBadgeText = "连接失败";
      tunnelBadgeClass = "err";
      tunnelSub = tunnel.error || "连接失败，请检查网络或 cloudflared。";
      tunnelBtnHtml = `<button id="btn-tunnel-start" class="primary-pill sm">重试开启</button>`;
    } else if (tunnel.installed === false) {
      tunnelBadgeText = "未安装";
      tunnelBadgeClass = "warn";
      tunnelSub = "未检测到 cloudflared，请先安装后重试。";
      tunnelBtnHtml = `<button id="btn-tunnel-start" class="glass-btn sm">重新检测</button>`;
    }

    const endpoints =
      info.remote_endpoints && info.remote_endpoints.length
        ? info.remote_endpoints
        : (info.remote_urls || []).map((url) => ({ kind: "lan", label: "局域网", url }));

    const listHtml = endpoints.length
      ? endpoints
          .map(
            (ep) => `
          <div class="pairing-box">
            <div class="pairing-item">
              <span class="pairing-badge kind-${escapeHtml(ep.kind || "other")}">${escapeHtml(ep.label || "网络")}</span>
              <span class="pairing-url mono">${escapeHtml(ep.url)}</span>
            </div>
            <button class="glass-btn sm" data-copy-text="${escapeHtml(ep.url)}">复制</button>
          </div>
        `
          )
          .join("")
      : tStarting
      ? '<p class="muted sm-text">等待分配公网链接...</p>'
      : "";

    const subHtml = tunnelSub ? `<p class="muted sm-text">${escapeHtml(tunnelSub)}</p>` : "";

    body.innerHTML = `
      <div class="tunnel-status-card">
        <div class="tunnel-status-head">
          <div class="tunnel-status-title">
            <strong>Cloudflare 公网隧道</strong>
            <span class="tunnel-pill ${tunnelBadgeClass}">${tunnelBadgeText}</span>
          </div>
          ${tunnelBtnHtml}
        </div>
        ${subHtml}
      </div>
      ${listHtml}
      <div class="pairing-token-row">
        <span class="muted">固定令牌：<code class="mono">${escapeHtml(info.token)}</code></span>
        <button id="btn-reset-token" class="glass-btn sm danger">重置令牌</button>
      </div>
    `;

    body.querySelectorAll("[data-copy-text]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(btn.getAttribute("data-copy-text") || "");
          showToast("配对链接已复制");
        } catch {
          showToast("请长按链接手动复制");
        }
      });
    });

    $("#btn-tunnel-start")?.addEventListener("click", async () => {
      const btn = $("#btn-tunnel-start");
      if (btn) btn.disabled = true;
      try {
        const nextInfo = await apiFetch("/api/tunnel/start", {
          method: "POST",
          body: JSON.stringify({ wait_seconds: 0.5 }),
        });
        renderRemoteModalContent(nextInfo);
      } catch (err) {
        if (btn) btn.disabled = false;
        showToast(err.message);
      }
    });

    $("#btn-tunnel-stop")?.addEventListener("click", async () => {
      const btn = $("#btn-tunnel-stop");
      if (btn) btn.disabled = true;
      stopTunnelPoll();
      try {
        const nextInfo = await apiFetch("/api/tunnel/stop", { method: "POST" });
        renderRemoteModalContent(nextInfo);
        showToast("已关闭 Cloudflare 公网隧道");
      } catch (err) {
        if (btn) btn.disabled = false;
        showToast(err.message);
      }
    });

    $("#btn-reset-token")?.addEventListener("click", async () => {
      const btn = $("#btn-reset-token");
      if (btn) btn.disabled = true;
      try {
        const nextInfo = await apiFetch("/api/pairing/reset", { method: "POST" });
        if (state.token && nextInfo.token) {
          state.token = nextInfo.token;
          localStorage.setItem(TOKEN_KEY, nextInfo.token);
          connectSSE();
        }
        renderRemoteModalContent(nextInfo);
        showToast("配对令牌已重置");
      } catch (err) {
        if (btn) btn.disabled = false;
        showToast(err.message);
      }
    });
  }

  async function openRemoteModal() {
    openModal("modal-remote");
    const body = $("#remote-pairing-body");
    body.innerHTML = '<p class="muted">正在读取远程隧道与网络状态...</p>';
    try {
      const info = await apiFetch("/api/pairing");
      renderRemoteModalContent(info);
    } catch (err) {
      body.innerHTML = `<p class="muted">${escapeHtml(err.message)}</p>`;
    }
  }


    return {
      openRemoteModal,
    };
  }

  window.ShiranuiRemoteModal = { create };
})();
