/**
 * MediaForge YouTube In-Page Player Sniffer (document_start - MAIN world, YouTube only)
 *
 * Ultra-lightweight design:
 * 1. Only activates on YouTube domains (all other sites use zero-overhead native webRequest).
 * 2. Zero-overhead fetch/XHR pass-through for non-player requests (no async wrapper, no XHR load
 *    listeners on non-player traffic).
 * 3. Extracts only slim { videoDetails, streamingData } fields and delivers once per video ID via
 *    window.postMessage + lightweight DOM store (works identically in Chromium & Firefox).
 */

(function () {
  "use strict";

  if (window.__MEDIAFORGE_SNIFFER_INITIALIZED__) return;
  window.__MEDIAFORGE_SNIFFER_INITIALIZED__ = true;

  const host = (window.location.hostname || "").toLowerCase();
  if (!host.includes("youtube.com") && !host.includes("youtu.be")) {
    return;
  }

  let lastDispatchedVideoId = "";
  let lastDispatchedTime = 0;

  function getCurrentUrlVideoId() {
    try {
      const parsed = new URL(window.location.href);
      const v = parsed.searchParams.get("v");
      if (v) return v;
      if (parsed.pathname.startsWith("/shorts/")) {
        return parsed.pathname.split("/shorts/")[1]?.split("/")[0]?.split("?")[0] || "";
      }
      if (parsed.pathname.startsWith("/embed/")) {
        return parsed.pathname.split("/embed/")[1]?.split("/")[0]?.split("?")[0] || "";
      }
      if (parsed.pathname.startsWith("/live/")) {
        return parsed.pathname.split("/live/")[1]?.split("/")[0]?.split("?")[0] || "";
      }
      if (parsed.hostname.includes("youtu.be")) {
        return parsed.pathname.slice(1).split("?")[0] || "";
      }
    } catch (e) {}
    return "";
  }

  function slimPlayerPayload(data) {
    const vd = data.videoDetails || {};
    const sd = data.streamingData || {};
    return {
      videoDetails: {
        videoId: vd.videoId || "",
        title: vd.title || "",
        lengthSeconds: vd.lengthSeconds || "",
      },
      streamingData: {
        formats: Array.isArray(sd.formats) ? sd.formats : [],
        adaptiveFormats: Array.isArray(sd.adaptiveFormats) ? sd.adaptiveFormats : [],
      },
    };
  }

  function broadcastPlayerData(data, source, force = false) {
    if (!data || typeof data !== "object" || !data.streamingData) return;

    const currentId = (data.videoDetails && data.videoDetails.videoId) || "";
    const urlVideoId = getCurrentUrlVideoId();
    // Guard against stale ytInitialPlayerResponse / background pre-fetches from a different video
    if (urlVideoId && currentId && currentId !== urlVideoId) {
      return;
    }
    const now = Date.now();

    // Skip duplicate dispatches for the same video ID unless explicitly forced
    if (!force && currentId && currentId === lastDispatchedVideoId) {
      return;
    }
    if (force && currentId && currentId === lastDispatchedVideoId && now - lastDispatchedTime < 1500) {
      return;
    }
    lastDispatchedVideoId = currentId;
    lastDispatchedTime = now;

    const slim = slimPlayerPayload(data);

    // 1. Update slim shared DOM store (allows instant 0ms read if content.js initializes later)
    try {
      let storeEl = document.getElementById("__mediaforge_player_store__");
      if (!storeEl) {
        storeEl = document.createElement("div");
        storeEl.id = "__mediaforge_player_store__";
        storeEl.style.display = "none";
        (document.body || document.documentElement).appendChild(storeEl);
      }
      storeEl.setAttribute("data-video-id", currentId);
      storeEl.setAttribute("data-source", source || "player");
      storeEl.setAttribute("data-timestamp", String(now));
      storeEl.textContent = JSON.stringify(slim);
    } catch (e) {}

    // 2. Single cross-world delivery via window.postMessage (works identically in Chromium & Firefox)
    try {
      window.postMessage(
        {
          type: "__MEDIAFORGE_PLAYER_DATA__",
          source: source || "player",
          videoDetails: slim.videoDetails,
          streamingData: slim.streamingData,
          timestamp: now,
        },
        "*"
      );
    } catch (e) {}
  }

  function isYouTubePlayerApiUrl(rawUrl) {
    return typeof rawUrl === "string" && (rawUrl.includes("/youtubei/v1/player") || rawUrl.includes("/player?"));
  }

  // === 1. Zero-overhead fetch() hook (pass-through untouched for 99.9% of requests) ===
  const originalFetch = window.fetch;
  if (typeof originalFetch === "function") {
    window.fetch = function (...args) {
      const promise = originalFetch.apply(this, args);
      try {
        const first = args[0];
        const rawUrl =
          typeof first === "string" ? first : (first && (first.url || first.href)) || "";
        if (isYouTubePlayerApiUrl(rawUrl)) {
          promise
            .then((response) => {
              try {
                if (response && response.ok) {
                  response
                    .clone()
                    .json()
                    .then((json) => {
                      if (json && json.streamingData) {
                        broadcastPlayerData(json, "fetch", false);
                      }
                    })
                    .catch(() => {});
                }
              } catch (e) {}
            })
            .catch(() => {});
        }
      } catch (e) {}
      return promise;
    };
  }

  // === 2. Zero-overhead XMLHttpRequest hook (attaches load listener ONLY for player API) ===
  const originalXhrOpen = XMLHttpRequest.prototype.open;
  const originalXhrSend = XMLHttpRequest.prototype.send;

  XMLHttpRequest.prototype.open = function (method, url, ...rest) {
    this._mf_url = typeof url === "string" ? url : (url && url.href) || "";
    return originalXhrOpen.call(this, method, url, ...rest);
  };

  XMLHttpRequest.prototype.send = function (...args) {
    if (isYouTubePlayerApiUrl(this._mf_url)) {
      this.addEventListener(
        "load",
        function () {
          try {
            const json = JSON.parse(this.responseText);
            if (json && json.streamingData) {
              broadcastPlayerData(json, "xhr", false);
            }
          } catch (e) {}
        },
        { once: true }
      );
    }
    return originalXhrSend.apply(this, args);
  };

  // === 3. Direct Player and Object Inspection ===
  function matchesCurrentUrl(resp) {
    if (!resp || !resp.streamingData) return false;
    const urlVideoId = getCurrentUrlVideoId();
    const respId = (resp.videoDetails && resp.videoDetails.videoId) || "";
    if (urlVideoId && respId && respId !== urlVideoId) {
      return false;
    }
    return true;
  }

  function checkExistingPlayer(force = false) {
    try {
      const player = document.getElementById("movie_player");
      if (player && typeof player.getPlayerResponse === "function") {
        const resp = player.getPlayerResponse();
        if (matchesCurrentUrl(resp)) {
          broadcastPlayerData(resp, "movie_player", force);
          return true;
        }
      }
    } catch (e) {}

    try {
      let resp = window.ytInitialPlayerResponse;
      if (typeof resp === "string") {
        try {
          resp = JSON.parse(resp);
        } catch (e) {}
      }
      if (matchesCurrentUrl(resp)) {
        broadcastPlayerData(resp, "ytInitialPlayerResponse", force);
        return true;
      }
    } catch (e) {}

    try {
      const config = window.ytplayer && window.ytplayer.config;
      if (config && config.args && config.args.raw_player_response) {
        let resp = config.args.raw_player_response;
        if (typeof resp === "string") {
          try {
            resp = JSON.parse(resp);
          } catch (e) {}
        }
        if (matchesCurrentUrl(resp)) {
          broadcastPlayerData(resp, "ytplayer.config", force);
          return true;
        }
      }
    } catch (e) {}

    return false;
  }

  // Lightweight startup check (stop immediately once player data is captured)
  if (!checkExistingPlayer(false)) {
    document.addEventListener(
      "DOMContentLoaded",
      () => {
        if (!checkExistingPlayer(false)) {
          setTimeout(() => checkExistingPlayer(false), 500);
        }
      },
      { once: true }
    );
  }

  // YouTube SPA Dynamic Navigation Listener (clear stale store immediately so old video data never leaks)
  window.addEventListener("yt-navigate-finish", () => {
    lastDispatchedVideoId = "";
    try {
      const storeEl = document.getElementById("__mediaforge_player_store__");
      if (storeEl) {
        storeEl.textContent = "";
        storeEl.removeAttribute("data-video-id");
      }
    } catch (e) {}
    if (!checkExistingPlayer(false)) {
      setTimeout(() => checkExistingPlayer(false), 350);
    }
  });

  // Explicit poll trigger from content.js (on-demand only)
  window.addEventListener("message", (event) => {
    if (event.data && event.data.type === "__MEDIAFORGE_POLL_PLAYER__") {
      checkExistingPlayer(true);
    }
  });
})();
