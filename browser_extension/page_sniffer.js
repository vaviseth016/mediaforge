/**
 * MediaForge In-Page Video Stream Sniffer (document_start - MAIN world)
 * 
 * Replicates IDM's document.js architecture:
 * 1. Hooks window.fetch and XMLHttpRequest to capture raw /youtubei/v1/player JSON responses,
 *    as well as .m3u8 HLS and .mpd DASH streaming manifests.
 * 2. Directly polls movie_player.getPlayerResponse(), window.ytInitialPlayerResponse,
 *    and window.ytplayer.config.
 * 3. Stores payload in a shared DOM element (__mediaforge_player_store__), dispatches
 *    CustomEvents (__MEDIAFORGE_PLAYER_EVENT__), and broadcasts via window.postMessage.
 */

(function () {
  "use strict";

  if (window.__MEDIAFORGE_SNIFFER_INITIALIZED__) return;
  window.__MEDIAFORGE_SNIFFER_INITIALIZED__ = true;

  let lastDispatchedVideoId = "";
  let lastDispatchedTime = 0;

  function broadcastPlayerData(data, source, force = false) {
    if (!data || typeof data !== "object") return;
    const streamingData = data.streamingData;
    const videoDetails = data.videoDetails || {};
    if (!streamingData) return;

    const currentId = videoDetails.videoId || "";
    const now = Date.now();

    // Throttle duplicate broadcasts for the same video within 1000ms unless forced
    if (!force && currentId && currentId === lastDispatchedVideoId && now - lastDispatchedTime < 1000) {
      return;
    }
    lastDispatchedVideoId = currentId;
    lastDispatchedTime = now;

    // 1. Store in shared DOM storage element (accessible to isolated world in 0ms)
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
      storeEl.textContent = JSON.stringify({ videoDetails, streamingData });
    } catch (e) {}

    // 2. Dispatch CustomEvent for synchronous in-DOM delivery
    try {
      document.dispatchEvent(new CustomEvent("__MEDIAFORGE_PLAYER_EVENT__", {
        detail: {
          source: source || "player",
          videoDetails: videoDetails,
          streamingData: streamingData,
          timestamp: now
        }
      }));
    } catch (e) {}

    // 3. Dispatch window.postMessage for cross-world event delivery
    try {
      window.postMessage({
        type: "__MEDIAFORGE_PLAYER_DATA__",
        source: source || "player",
        videoDetails: videoDetails,
        streamingData: streamingData,
        timestamp: now
      }, "*");
    } catch (e) {}
  }

  function broadcastDirectStream(media) {
    if (!media || !media.url) return;
    try {
      document.dispatchEvent(new CustomEvent("__MEDIAFORGE_DIRECT_STREAM__", {
        detail: media
      }));
      window.postMessage({
        type: "__MEDIAFORGE_DIRECT_STREAM__",
        media: media
      }, "*");
    } catch (e) {}
  }

  // === 1. Intercept fetch() API ===
  const originalFetch = window.fetch;
  if (typeof originalFetch === "function") {
    window.fetch = async function (...args) {
      const response = await originalFetch.apply(this, args);
      try {
        const rawUrl = (typeof args[0] === "string") ? args[0] : (args[0]?.url || args[0]?.href || String(args[0] || ""));
        if (rawUrl) {
          if (rawUrl.includes("/youtubei/v1/player") || rawUrl.includes("/player?")) {
            const clone = response.clone();
            clone.json().then((json) => {
              if (json && json.streamingData) {
                broadcastPlayerData(json, "fetch", true);
              }
            }).catch(() => {});
          } else if (rawUrl.includes(".m3u8") || rawUrl.includes(".mpd")) {
            broadcastDirectStream({
              url: rawUrl,
              type: rawUrl.includes(".m3u8") ? "hls" : "dash",
              format: rawUrl.includes(".m3u8") ? "HLS Master Stream (.m3u8)" : "DASH Manifest (.mpd)",
              timestamp: Date.now()
            });
          }
        }
      } catch (err) {}
      return response;
    };
  }

  // === 2. Intercept XMLHttpRequest ===
  const originalXhrOpen = XMLHttpRequest.prototype.open;
  const originalXhrSend = XMLHttpRequest.prototype.send;

  XMLHttpRequest.prototype.open = function (method, url, ...rest) {
    this._mf_url = typeof url === "string" ? url : (url?.href || String(url || ""));
    return originalXhrOpen.call(this, method, url, ...rest);
  };

  XMLHttpRequest.prototype.send = function (...args) {
    this.addEventListener("load", function () {
      try {
        const url = this._mf_url || "";
        if (url) {
          if (url.includes("/youtubei/v1/player") || url.includes("/player?")) {
            const json = JSON.parse(this.responseText);
            if (json && json.streamingData) {
              broadcastPlayerData(json, "xhr", true);
            }
          } else if (url.includes(".m3u8") || url.includes(".mpd")) {
            broadcastDirectStream({
              url: url,
              type: url.includes(".m3u8") ? "hls" : "dash",
              format: url.includes(".m3u8") ? "HLS Master Stream (.m3u8)" : "DASH Manifest (.mpd)",
              timestamp: Date.now()
            });
          }
        }
      } catch (e) {}
    });
    return originalXhrSend.apply(this, args);
  };

  // === 3. Direct Player and Object Inspection ===
  function checkExistingPlayer(force = false) {
    // A. Player element API: movie_player.getPlayerResponse()
    try {
      const player = document.getElementById("movie_player") || document.querySelector(".html5-video-player");
      if (player && typeof player.getPlayerResponse === "function") {
        const resp = player.getPlayerResponse();
        if (resp && resp.streamingData) {
          broadcastPlayerData(resp, "movie_player", force);
          return true;
        }
      }
    } catch (e) {}

    // B. Global window.ytInitialPlayerResponse
    try {
      let resp = window.ytInitialPlayerResponse;
      if (typeof resp === "string") {
        try { resp = JSON.parse(resp); } catch(e) {}
      }
      if (resp && resp.streamingData) {
        broadcastPlayerData(resp, "ytInitialPlayerResponse", force);
        return true;
      }
    } catch (e) {}

    // C. ytplayer config args
    try {
      const config = window.ytplayer && window.ytplayer.config;
      if (config && config.args && config.args.raw_player_response) {
        let resp = config.args.raw_player_response;
        if (typeof resp === "string") {
          try { resp = JSON.parse(resp); } catch(e) {}
        }
        if (resp && resp.streamingData) {
          broadcastPlayerData(resp, "ytplayer.config", force);
          return true;
        }
      }
    } catch (e) {}

    return false;
  }

  // Scan on startup and during loading phases
  checkExistingPlayer(true);
  [150, 400, 800, 1500, 3000].forEach((ms) => setTimeout(() => checkExistingPlayer(false), ms));

  document.addEventListener("DOMContentLoaded", () => {
    checkExistingPlayer(true);
    setTimeout(() => checkExistingPlayer(false), 500);
  });
  window.addEventListener("load", () => {
    checkExistingPlayer(true);
    setTimeout(() => checkExistingPlayer(false), 1000);
  });

  // YouTube SPA Dynamic Navigation Listener
  window.addEventListener("yt-navigate-finish", () => {
    lastDispatchedVideoId = "";
    checkExistingPlayer(true);
    setTimeout(() => checkExistingPlayer(true), 200);
    setTimeout(() => checkExistingPlayer(true), 800);
    setTimeout(() => checkExistingPlayer(true), 2000);
  });

  // Explicit poll trigger from content.js
  window.addEventListener("message", (event) => {
    if (event.data && event.data.type === "__MEDIAFORGE_POLL_PLAYER__") {
      checkExistingPlayer(true);
    }
  });
  document.addEventListener("__MEDIAFORGE_POLL_PLAYER__", () => {
    checkExistingPlayer(true);
  });
})();
