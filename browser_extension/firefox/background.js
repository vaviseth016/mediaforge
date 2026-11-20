/**
 * MediaForge Video Downloader - Service Worker (Background Script)
 *
 * Implements IDM-style network stream interception and local desktop bridge communication.
 */

const DEFAULT_BRIDGE_PORT = 8765;
const DEFAULT_WS_PORT = 8766;
const PORT_SCAN_RANGE = 10;

// Cross-browser WebExtensions API shim (Brave, Chrome, Edge, Opera, Vivaldi, Arc, Whale, Firefox)
if (typeof globalThis.chrome === "undefined" && typeof globalThis.browser !== "undefined") {
  globalThis.chrome = globalThis.browser;
}

function detectBrowserClientName() {
  try {
    if (typeof navigator !== "undefined") {
      if (navigator.brave && typeof navigator.brave.isBrave === "function") {
        return "Brave";
      }
      const ua = String(navigator.userAgent || "");
      if (ua.includes("Brave")) return "Brave";
      if (ua.includes("Edg/")) return "Edge";
      if (ua.includes("OPR/") || ua.includes("Opera")) return "Opera";
      if (ua.includes("Vivaldi")) return "Vivaldi";
      if (ua.includes("Whale/")) return "Whale";
      if (ua.includes("Firefox/")) return "Firefox";
      if (ua.includes("Chrome/")) return "Chrome";
    }
  } catch (e) {}
  return "BrowserExtension";
}

let bridgeWs = null;
let bridgeWsConnected = false;
let currentHttpPort = DEFAULT_BRIDGE_PORT;
let currentWsPort = DEFAULT_WS_PORT;
let wsReconnectTimer = null;
const latestDownloads = new Map(); // id -> { id, title, percent, speed, eta, stage }

const MEDIA_EXTENSIONS = [
  ".m3u8", ".mpd", ".mp4", ".webm", ".mkv", ".mov", ".flv", ".ts",
  ".m4v", ".mp3", ".m4a", ".aac", ".flac", ".wav", ".opus"
];

// MIME types that indicate downloadable media streams
const STREAMING_MIME_TYPES = new Set([
  "application/vnd.apple.mpegurl",
  "application/x-mpegurl",
  "audio/x-mpegurl",
  "audio/mpegurl",
  "video/mpegurl",
  "video/x-mpegurl",
  "application/dash+xml",
  "video/vnd.ms-sstr+xml",
  "application/f4m",
  "application/octet-stream-m3u8"
]);

const VIDEO_MIME_TYPES = new Set([
  "video/mp4",
  "video/webm",
  "video/x-matroska",
  "video/quicktime",
  "video/x-msvideo",
  "video/x-flv",
  "video/x-ms-wmv",
  "video/3gpp",
  "video/3gpp2",
  "video/mp2t",
  "video/ts",
  "video/ogg",
  "video/x-m4v"
]);

const AUDIO_MIME_TYPES = new Set([
  "audio/mpeg",
  "audio/mp3",
  "audio/mp4",
  "audio/x-m4a",
  "audio/aac",
  "audio/flac",
  "audio/ogg",
  "audio/opus",
  "audio/wav",
  "audio/webm"
]);

// In-memory store: tabId -> Array of detected media items (mirrored to chrome.storage.session for MV3 SW persistence)
const tabMediaStore = new Map();
const SESSION_MEDIA_KEY = "mf_tab_media_v1";
const SESSION_PORTS_KEY = "mf_bridge_ports_v1";
const RECONNECT_ALARM_NAME = "mf_bridge_reconnect";
const MAX_PERSISTED_TABS = 50;
const MAX_PERSISTED_ITEMS_PER_TAB = 30;
let _sessionHydrationPromise = null;
let _persistMediaTimer = null;

function getSessionStorageArea() {
  try {
    if (typeof chrome !== "undefined" && chrome.storage) {
      if (chrome.storage.session) return chrome.storage.session;
      if (chrome.storage.local) return chrome.storage.local;
    }
  } catch (e) {}
  return null;
}

function persistBridgePorts() {
  const area = getSessionStorageArea();
  if (!area || typeof area.set !== "function") return;
  try {
    area.set(
      {
        [SESSION_PORTS_KEY]: {
          httpPort: currentHttpPort,
          wsPort: currentWsPort,
        },
      },
      () => {
        if (chrome.runtime && chrome.runtime.lastError) void chrome.runtime.lastError;
      }
    );
  } catch (e) {}
}

function flushPersistTabMedia() {
  _persistMediaTimer = null;
  const area = getSessionStorageArea();
  if (!area || typeof area.set !== "function") return;
  try {
    const entries = Array.from(tabMediaStore.entries()).slice(-MAX_PERSISTED_TABS);
    const snapshot = {};
    for (const [tid, items] of entries) {
      if (Array.isArray(items) && items.length > 0) {
        snapshot[String(tid)] = items.slice(0, MAX_PERSISTED_ITEMS_PER_TAB);
      }
    }
    area.set({ [SESSION_MEDIA_KEY]: snapshot }, () => {
      if (chrome.runtime && chrome.runtime.lastError) void chrome.runtime.lastError;
    });
  } catch (e) {}
}

function schedulePersistTabMedia(immediate = false) {
  if (immediate) {
    if (_persistMediaTimer) {
      clearTimeout(_persistMediaTimer);
      _persistMediaTimer = null;
    }
    flushPersistTabMedia();
    return;
  }
  if (!_persistMediaTimer) {
    _persistMediaTimer = setTimeout(flushPersistTabMedia, 120);
  }
}

function ensureSessionHydrated() {
  if (_sessionHydrationPromise) return _sessionHydrationPromise;
  const area = getSessionStorageArea();
  if (!area || typeof area.get !== "function") {
    _sessionHydrationPromise = Promise.resolve();
    return _sessionHydrationPromise;
  }
  _sessionHydrationPromise = new Promise((resolve) => {
    try {
      area.get([SESSION_MEDIA_KEY, SESSION_PORTS_KEY], (res) => {
        if (chrome.runtime && chrome.runtime.lastError) {
          void chrome.runtime.lastError;
          resolve();
          return;
        }
        if (res && res[SESSION_PORTS_KEY]) {
          const savedPorts = res[SESSION_PORTS_KEY];
          if (typeof savedPorts.httpPort === "number" && savedPorts.httpPort >= 1024) {
            currentHttpPort = savedPorts.httpPort;
          }
          if (typeof savedPorts.wsPort === "number" && savedPorts.wsPort >= 1024) {
            currentWsPort = savedPorts.wsPort;
          }
        }
        if (res && res[SESSION_MEDIA_KEY] && typeof res[SESSION_MEDIA_KEY] === "object") {
          for (const [tidStr, items] of Object.entries(res[SESSION_MEDIA_KEY])) {
            const tid = parseInt(tidStr, 10);
            if (!Number.isNaN(tid) && Array.isArray(items) && items.length > 0) {
              if (!tabMediaStore.has(tid)) {
                tabMediaStore.set(tid, items);
              }
            }
          }
        }
        resolve();
      });
    } catch (e) {
      resolve();
    }
  });
  return _sessionHydrationPromise;
}

function scheduleBridgeReconnectAlarm() {
  try {
    if (typeof chrome !== "undefined" && chrome.alarms && typeof chrome.alarms.create === "function") {
      chrome.alarms.create(RECONNECT_ALARM_NAME, {
        delayInMinutes: 0.5,
        periodInMinutes: 1,
      });
    }
  } catch (e) {}
}

function clearBridgeReconnectAlarm() {
  try {
    if (typeof chrome !== "undefined" && chrome.alarms && typeof chrome.alarms.clear === "function") {
      chrome.alarms.clear(RECONNECT_ALARM_NAME, () => {
        if (chrome.runtime && chrome.runtime.lastError) void chrome.runtime.lastError;
      });
    }
  } catch (e) {}
}

if (typeof chrome !== "undefined" && chrome.alarms && chrome.alarms.onAlarm) {
  chrome.alarms.onAlarm.addListener((alarm) => {
    if (alarm && alarm.name === RECONNECT_ALARM_NAME) {
      ensureSessionHydrated().then(() => {
        if (!bridgeWsConnected) {
          checkBridgeHealth();
        } else {
          clearBridgeReconnectAlarm();
        }
      });
    }
  });
}

if (typeof chrome !== "undefined" && chrome.runtime) {
  if (chrome.runtime.onStartup) {
    chrome.runtime.onStartup.addListener(() => {
      ensureSessionHydrated().then(() => checkBridgeHealth());
    });
  }
  if (chrome.runtime.onInstalled) {
    chrome.runtime.onInstalled.addListener(() => {
      ensureSessionHydrated().then(() => checkBridgeHealth());
    });
  }
}

/**
 * Clean up tab media store when tab navigates or closes
 */
chrome.tabs.onRemoved.addListener((tabId) => {
  if (tabMediaStore.delete(tabId)) {
    schedulePersistTabMedia(true);
  }
});

/**
 * Safely send a message to a tab, suppressing unhandled connection errors on chrome:// and non-injected pages
 */
function safeSendTabMessage(tabId, message, url = "") {
  if (typeof tabId !== "number" || tabId < 0) return;
  const targetUrl = url || (message && message.url) || "";
  if (
    targetUrl &&
    (targetUrl.startsWith("chrome://") ||
      targetUrl.startsWith("brave://") ||
      targetUrl.startsWith("edge://") ||
      targetUrl.startsWith("opera://") ||
      targetUrl.startsWith("vivaldi://") ||
      targetUrl.startsWith("arc://") ||
      targetUrl.startsWith("whale://") ||
      targetUrl.startsWith("chrome-extension://") ||
      targetUrl.startsWith("moz-extension://") ||
      targetUrl.startsWith("extension://") ||
      targetUrl.startsWith("about:") ||
      targetUrl.startsWith("view-source:"))
  ) {
    return;
  }
  try {
    // Suppress "Unchecked runtime.lastError: Could not establish connection. Receiving end does not exist"
    // by providing a callback that marks runtime.lastError as checked.
    chrome.tabs.sendMessage(tabId, message, () => {
      if (chrome.runtime.lastError) {
        void chrome.runtime.lastError;
      }
    });
  } catch (e) {}
}

function safeBroadcastMessage(message) {
  try {
    // Suppress unchecked runtime.lastError when no popup or external listener is active
    chrome.runtime.sendMessage(message, () => {
      if (chrome.runtime.lastError) {
        void chrome.runtime.lastError;
      }
    });
  } catch (e) {}
}

chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  if (changeInfo.url) {
    if (tabMediaStore.delete(tabId)) {
      schedulePersistTabMedia(true);
    }
    updateBadge(tabId, 0);
  }
  // Only send navigation notification when the page is fully loaded and content scripts are active
  if (changeInfo.status === "complete" && tab && tab.url) {
    safeSendTabMessage(tabId, {
      action: "PAGE_NAVIGATED",
      url: tab.url,
      tabTitle: tab.title || ""
    }, tab.url);
  }
});

if (chrome.webNavigation && chrome.webNavigation.onHistoryStateUpdated) {
  chrome.webNavigation.onHistoryStateUpdated.addListener((details) => {
    if (details.frameId === 0 && details.tabId >= 0) {
      if (tabMediaStore.delete(details.tabId)) {
        schedulePersistTabMedia(true);
      }
      updateBadge(details.tabId, 0);
      safeSendTabMessage(details.tabId, {
        action: "PAGE_NAVIGATED",
        url: details.url
      }, details.url);
    }
  });
}

// Store captured outgoing request headers (Referer, Origin, User-Agent, Authorization) per URL
const capturedRequestHeaders = new Map();
const MAX_CAPTURED_HEADERS = 300;

function handleOutgoingRequestHeaders(details) {
  if (!details || details.tabId < 0 || !details.url || !details.requestHeaders) return;
  const urlLower = details.url.toLowerCase();
  const isInteresting =
    urlLower.includes(".m3u8") ||
    urlLower.includes(".mpd") ||
    urlLower.includes(".mp4") ||
    urlLower.includes(".webm") ||
    urlLower.includes(".mkv") ||
    urlLower.includes(".mp3") ||
    urlLower.includes(".m4a") ||
    urlLower.includes(".zip") ||
    urlLower.includes(".rar") ||
    urlLower.includes(".iso") ||
    urlLower.includes(".exe") ||
    urlLower.includes(".pdf") ||
    details.type === "media";
  if (!isInteresting) return;

  const hdrs = {};
  for (const h of details.requestHeaders) {
    if (!h.name || !h.value) continue;
    const lower = h.name.toLowerCase();
    if (
      lower === "referer" ||
      lower === "origin" ||
      lower === "user-agent" ||
      lower === "authorization" ||
      lower === "accept-language"
    ) {
      hdrs[h.name] = h.value;
    }
  }
  if (Object.keys(hdrs).length > 0) {
    if (capturedRequestHeaders.has(details.url)) {
      capturedRequestHeaders.delete(details.url);
    } else if (capturedRequestHeaders.size >= MAX_CAPTURED_HEADERS) {
      const oldestKey = capturedRequestHeaders.keys().next().value;
      if (oldestKey) capturedRequestHeaders.delete(oldestKey);
    }
    capturedRequestHeaders.set(details.url, hdrs);
  }
}

// Filter webRequest at the native browser network layer to skip images, CSS, scripts, fonts, pings,
// and websockets (~80-85% of page traffic) while preserving 100% of media streams and file downloads.
const WEB_REQUEST_TYPES = [
  "media",
  "xmlhttprequest",
  "other",
  "object",
  "sub_frame",
  "main_frame",
];

if (typeof chrome !== "undefined" && chrome.webRequest && chrome.webRequest.onSendHeaders) {
  try {
    chrome.webRequest.onSendHeaders.addListener(
      handleOutgoingRequestHeaders,
      { urls: ["<all_urls>"], types: WEB_REQUEST_TYPES },
      ["requestHeaders", "extraHeaders"]
    );
  } catch (e) {
    // Fallback if extraHeaders is not supported (e.g. Firefox or older Chromium builds)
    try {
      chrome.webRequest.onSendHeaders.addListener(
        handleOutgoingRequestHeaders,
        { urls: ["<all_urls>"], types: WEB_REQUEST_TYPES },
        ["requestHeaders"]
      );
    } catch (e2) {}
  }
}

/**
 * Inspect HTTP response headers to detect streaming manifests and video files
 */
chrome.webRequest.onHeadersReceived.addListener(
  (details) => {
    // Only inspect top-level tabs and valid media requests
    if (details.tabId < 0) return;

    const url = details.url;
    if (!url || url.startsWith("chrome-extension://") || url.startsWith("data:") || url.startsWith("blob:")) {
      return;
    }

    // PERFORMANCE FIX: Fast early-exit for obviously non-media URLs.
    // Only proceed if the URL contains a media-related extension or the path
    // looks like it could be a streaming manifest. This skips ~95% of requests
    // (CSS, JS, images, fonts, API calls, tracking pixels) without header parsing.
    const urlLower = url.toLowerCase();
    const hasMediaHint =
      urlLower.includes(".m3u8") ||
      urlLower.includes(".mpd") ||
      urlLower.includes(".mp4") ||
      urlLower.includes(".webm") ||
      urlLower.includes(".mkv") ||
      urlLower.includes(".ts") ||
      urlLower.includes(".mp3") ||
      urlLower.includes(".m4a") ||
      urlLower.includes(".m4v") ||
      urlLower.includes(".flv") ||
      urlLower.includes(".mov") ||
      urlLower.includes(".aac") ||
      urlLower.includes(".flac") ||
      urlLower.includes(".wav") ||
      urlLower.includes(".opus");

    // Check Content-Type header only if URL doesn't have a media hint
    let contentType = "";
    let contentLength = 0;

    if (!hasMediaHint) {
      // Quick scan headers for media Content-Type
      let isMediaContentType = false;
      for (const h of details.responseHeaders || []) {
        const name = h.name.toLowerCase();
        if (name === "content-type" && h.value) {
          contentType = h.value.split(";")[0].trim().toLowerCase();
          if (STREAMING_MIME_TYPES.has(contentType) || VIDEO_MIME_TYPES.has(contentType) || AUDIO_MIME_TYPES.has(contentType)) {
            isMediaContentType = true;
          }
          break; // Content-Type found, no need to continue header scan
        }
      }
      if (!isMediaContentType) return; // Not a media response, skip entirely
    }

    // Full header parsing (only reached for ~5% of requests that look like media)
    let totalRangeSize = 0;
    for (const h of details.responseHeaders || []) {
      const name = h.name.toLowerCase();
      if (name === "content-type" && h.value && !contentType) {
        contentType = h.value.split(";")[0].trim().toLowerCase();
      } else if (name === "content-range" && h.value) {
        // e.g. "bytes 0-104857599/524288000"
        const match = h.value.match(/\/(\d+)$/);
        if (match) {
          totalRangeSize = parseInt(match[1], 10) || 0;
        }
      } else if (name === "content-length" && h.value && !contentLength) {
        contentLength = parseInt(h.value, 10) || 0;
      }
    }
    // If server provided full video size via Content-Range, prefer it over single chunk's Content-Length
    if (totalRangeSize > 0) {
      contentLength = totalRangeSize;
    }

    let urlPath = "";
    try {
      urlPath = new URL(url).pathname.toLowerCase();
    } catch (e) {
      return;
    }
    const isM3U8 = urlPath.includes(".m3u8") || STREAMING_MIME_TYPES.has(contentType);
    const isMPD = urlPath.includes(".mpd") || contentType === "application/dash+xml";
    const isDirectVideo = VIDEO_MIME_TYPES.has(contentType) ||
      MEDIA_EXTENSIONS.some(ext => urlPath.endsWith(ext));
    const isDirectAudio = AUDIO_MIME_TYPES.has(contentType);

    if (isM3U8 || isMPD || isDirectVideo || isDirectAudio) {
      // Filter out tiny fragments and tracking beacons (<50KB unless manifest)
      if (!isM3U8 && !isMPD && contentLength > 0 && contentLength < 50000) {
        return;
      }

      // Ignore individual .ts segments if they have range or segment parameters
      if (urlPath.endsWith(".ts") && (url.includes("segment") || url.includes("range="))) {
        return;
      }

      let type = "video";
      let format = "MP4 Video";
      if (isM3U8) {
        type = "hls";
        format = "HLS Stream (.m3u8)";
      } else if (isMPD) {
        type = "dash";
        format = "DASH Manifest (.mpd)";
      } else if (isDirectAudio) {
        type = "audio";
        format = "Audio Stream";
      }

      addMediaForTab(details.tabId, {
        url: url,
        type: type,
        format: format,
        contentType: contentType,
        contentLength: contentLength,
        timestamp: Date.now()
      });
    }
  },
  { urls: ["<all_urls>"], types: WEB_REQUEST_TYPES },
  ["responseHeaders"]
);

/**
 * Helpers for comparing HLS manifest paths (distinguishing same-video sub-renditions
 * from new episodes/videos loaded on the same SPA tab URL).
 */
function getUrlBaseWithoutQuery(rawUrl) {
  try {
    const u = new URL(rawUrl);
    return `${u.origin}${u.pathname}`;
  } catch (e) {
    return String(rawUrl || "").split("?")[0];
  }
}

function getUrlDirectoryPrefix(rawUrl) {
  const base = getUrlBaseWithoutQuery(rawUrl);
  const slashIdx = base.lastIndexOf("/");
  return slashIdx >= 0 ? base.slice(0, slashIdx + 1) : base;
}

/**
 * Store detected media stream and notify tab content script & badge.
 * Stores streams newest-first so switching episodes/servers on the same SPA URL
 * (e.g. SabayFlix, KissKH, DramaBox, FlickReels) always targets the currently playing video.
 */
function addMediaForTab(tabId, mediaItem) {
  let list = tabMediaStore.get(tabId);
  if (!list) {
    list = [];
    tabMediaStore.set(tabId, list);
  }

  const notifyTab = (item, replaceHls = false) => {
    schedulePersistTabMedia();
    updateBadge(tabId, list.length);
    chrome.tabs.get(tabId, (tab) => {
      if (chrome.runtime.lastError || !tab) {
        void chrome.runtime.lastError;
        return;
      }
      const tabTitle = tab.title || "";
      safeSendTabMessage(tabId, {
        action: "NEW_MEDIA_DETECTED",
        media: item,
        replaceHls: replaceHls,
        tabTitle: tabTitle,
        totalCount: list.length
      }, tab.url || "");
    });
  };

  // Handle HLS manifests: identify master playlist vs sub-renditions vs NEW episode/video manifests
  if (mediaItem.type === "hls") {
    const newBase = getUrlBaseWithoutQuery(mediaItem.url);
    const newDir = getUrlDirectoryPrefix(mediaItem.url);
    let newPathOnly = "";
    try {
      newPathOnly = new URL(mediaItem.url).pathname;
    } catch (e) {}

    const isMaster = /(?:^|\/)(?:master|main)\.m3u8$/i.test(newPathOnly) || /master\.m3u8/i.test(mediaItem.url);
    const isSubRendition =
      !isMaster &&
      (/\b(audio|tracks-a|tracks-v|sound|chunklist|sub|segment|subtitle|caption|vtt)\b/i.test(mediaItem.url) ||
        /\/(144|240|360|480|540|720|1080|1440|2160)p?([/._-]|$)/i.test(newPathOnly) ||
        mediaItem.url.includes("rendition"));

    const existingHlsIndex = list.findIndex(item => item.type === "hls");
    if (existingHlsIndex !== -1) {
      const existing = list[existingHlsIndex];
      const existBase = getUrlBaseWithoutQuery(existing.url);
      const existDir = getUrlDirectoryPrefix(existing.url);
      const existingIsMaster = /master\.m3u8/i.test(existing.url);

      // Exact same manifest path already tracked -> ignore duplicate fetch
      if (newBase === existBase) {
        return;
      }

      // Discard sub-rendition variants (720p/audio/chunklist) when we already have an HLS manifest
      if (isSubRendition) {
        return;
      }

      // If existing is a master playlist and the new manifest sits under the exact same stream folder
      // (e.g. /ep1/master.m3u8 -> /ep1/prog_index.m3u8 or /ep1/hd/index.m3u8), treat as a variant and skip.
      if (!isMaster && existingIsMaster && newDir.startsWith(existDir)) {
        return;
      }

      // Otherwise this is either:
      //  - a master playlist upgrading a non-master, OR
      //  - a NEW episode / new server / post-ad video manifest loaded on the same tab URL!
      // Replace the old HLS entry and promote the new episode's manifest to index 0.
      list.splice(existingHlsIndex, 1);
      list.unshift(mediaItem);
      if (list.length > MAX_PERSISTED_ITEMS_PER_TAB) {
        list.length = MAX_PERSISTED_ITEMS_PER_TAB;
      }
      notifyTab(mediaItem, true);
      return;
    }

    // Ignore orphan sub-rendition only if we already have nothing? No — keep if first manifest.
  }

  // Deduplicate by URL without query params or exact URL
  const newBaseNoQuery = mediaItem.url.split("?")[0];
  const exists = list.some(item => item.url === mediaItem.url ||
    (item.url.split("?")[0] === newBaseNoQuery && item.type === mediaItem.type));

  if (!exists) {
    // Always place newest detected stream FIRST (index 0) so active video / post-ad / latest episode wins
    list.unshift(mediaItem);
    if (list.length > MAX_PERSISTED_ITEMS_PER_TAB) {
      list.length = MAX_PERSISTED_ITEMS_PER_TAB;
    }
    notifyTab(mediaItem, mediaItem.type === "hls");
  }
}

/**
 * Update the extension icon badge number safely
 */
function updateBadge(tabId, count) {
  if (typeof tabId !== "number" || tabId < 0) return;
  try {
    if (count > 0) {
      chrome.action.setBadgeText({ tabId, text: count > 99 ? "99+" : count.toString() }, () => {
        void chrome.runtime.lastError;
      });
      chrome.action.setBadgeBackgroundColor({ tabId, color: "#0071E3" }, () => {
        void chrome.runtime.lastError;
      });
      if (typeof chrome.action.setBadgeTextColor === "function") {
        chrome.action.setBadgeTextColor({ tabId, color: "#FFFFFF" }, () => {
          void chrome.runtime.lastError;
        });
      }
    } else {
      chrome.action.setBadgeText({ tabId, text: "" }, () => {
        void chrome.runtime.lastError;
      });
    }
  } catch (e) {}
}

/**
 * Initialize or reconnect WebSocket client to MediaForge desktop app
 */
function initWebSocketBridge(port = null) {
  if (port) currentWsPort = port;
  if (bridgeWs && (bridgeWs.readyState === WebSocket.OPEN || bridgeWs.readyState === WebSocket.CONNECTING)) {
    return;
  }

  try {
    const wsUrl = `ws://127.0.0.1:${currentWsPort}`;
    bridgeWs = new WebSocket(wsUrl);

    bridgeWs.onopen = () => {
      bridgeWsConnected = true;
      if (wsReconnectTimer) {
        clearTimeout(wsReconnectTimer);
        wsReconnectTimer = null;
      }
      clearBridgeReconnectAlarm();
      console.log(`[MediaForge] WebSocket bridge connected at ${wsUrl}`);
    };

    bridgeWs.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data);
        handleBridgeWebSocketMessage(msg);
      } catch (e) {
        console.debug("[MediaForge] Non-JSON WebSocket message:", event.data);
      }
    };

    bridgeWs.onerror = () => {
      bridgeWsConnected = false;
    };

    bridgeWs.onclose = () => {
      bridgeWsConnected = false;
      bridgeWs = null;
      scheduleBridgeReconnectAlarm();
      // Probe desktop health before attempting reconnect
      if (!wsReconnectTimer) {
        wsReconnectTimer = setTimeout(() => {
          wsReconnectTimer = null;
          checkBridgeHealth();
        }, 5000);
      }
    };
  } catch (err) {
    bridgeWsConnected = false;
    bridgeWs = null;
    scheduleBridgeReconnectAlarm();
    if (!wsReconnectTimer) {
      wsReconnectTimer = setTimeout(() => {
        wsReconnectTimer = null;
        checkBridgeHealth();
      }, 5000);
    }
  }
}

/**
 * Process events streamed from MediaForge desktop app over WebSocket
 */
function handleBridgeWebSocketMessage(msg) {
  if (!msg || !msg.event) return;

  if (msg.event === "welcome") {
    bridgeWsConnected = true;
    console.log("[MediaForge] Handshake established with desktop app:", msg.app, msg.version);
    return;
  }

  if (msg.event === "download_progress" && msg.data) {
    const data = msg.data;
    latestDownloads.set(data.id, data);
    const pct = Math.round(data.percent || 0);

    // Update browser action badge with real-time percentage
    if (pct > 0 && pct < 100) {
      try {
        chrome.action.setBadgeText({ text: `${pct}%` }, () => {
          void chrome.runtime.lastError;
        });
        chrome.action.setBadgeBackgroundColor({ color: "#2563eb" }, () => {
          void chrome.runtime.lastError;
        });
      } catch (e) {}
    }

    // Forward to any open popup or tab listeners
    safeBroadcastMessage({
      action: "WS_DOWNLOAD_PROGRESS",
      data: data
    });
    return;
  }

  if (msg.event === "download_completed" && msg.data) {
    const data = msg.data;
    latestDownloads.delete(data.id);

    // Show checkmark on badge
    try {
      chrome.action.setBadgeText({ text: "✓" }, () => {
        void chrome.runtime.lastError;
      });
      chrome.action.setBadgeBackgroundColor({ color: "#16a34a" }, () => {
        void chrome.runtime.lastError;
      });
      setTimeout(() => {
        try {
          chrome.action.setBadgeText({ text: "" }, () => {
            void chrome.runtime.lastError;
          });
        } catch (e) {}
      }, 4000);
    } catch (e) {}

    // Forward to popup / tabs
    safeBroadcastMessage({
      action: "WS_DOWNLOAD_COMPLETED",
      data: data
    });
    return;
  }

  if (msg.event === "download_failed" && msg.data) {
    const data = msg.data;
    latestDownloads.delete(data.id);

    // Show alert on badge
    try {
      chrome.action.setBadgeText({ text: "!" }, () => {
        void chrome.runtime.lastError;
      });
      chrome.action.setBadgeBackgroundColor({ color: "#dc2626" }, () => {
        void chrome.runtime.lastError;
      });
      setTimeout(() => {
        try {
          chrome.action.setBadgeText({ text: "" }, () => {
            void chrome.runtime.lastError;
          });
        } catch (e) {}
      }, 5000);
    } catch (e) {}

    // Forward to popup / tabs
    safeBroadcastMessage({
      action: "WS_DOWNLOAD_FAILED",
      data: data
    });
    return;
  }
}

/**
 * Probe a single local port for MediaForge bridge health (fast 350ms localhost timeout)
 */
async function probeBridgePort(port, timeoutMs = 350) {
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const resp = await fetch(`http://127.0.0.1:${port}/health`, {
      method: "GET",
      cache: "no-store",
      signal: controller.signal
    });
    if (resp.ok) {
      const data = await resp.json();
      if (data && (data.status === "ok" || data.app)) {
        return { port, data };
      }
    }
  } catch (err) {
    // Port not active
  } finally {
    clearTimeout(timeoutId);
  }
  return null;
}

let _activeHealthCheckPromise = null;

/**
 * Query MediaForge local bridge server health:
 * 1. Fast-path single probe on last known port (<5ms when desktop is running).
 * 2. Parallel fallback scan across candidate ports (350ms total instead of 12s sequential).
 * 3. Single-flight coalescing so simultaneous callers never duplicate localhost probes.
 */
async function checkBridgeHealth() {
  if (_activeHealthCheckPromise) {
    return await _activeHealthCheckPromise;
  }

  _activeHealthCheckPromise = (async () => {
    await ensureSessionHydrated();

    const applyHit = (hit) => {
      const { port, data } = hit;
      const nextHttpPort = data.port || port;
      const nextWsPort = data.ws_port || currentWsPort;
      const portsChanged = nextHttpPort !== currentHttpPort || nextWsPort !== currentWsPort;
      currentHttpPort = nextHttpPort;
      if (portsChanged) {
        currentWsPort = nextWsPort;
        persistBridgePorts();
      }
      if (data.ws_port && data.ws_port !== currentWsPort) {
        currentWsPort = data.ws_port;
        persistBridgePorts();
        initWebSocketBridge(data.ws_port);
      } else if (!bridgeWsConnected) {
        initWebSocketBridge(nextWsPort);
      }
      return {
        connected: true,
        app: data.app,
        version: data.version,
        port: currentHttpPort,
        ws_port: nextWsPort,
        ws_connected: bridgeWsConnected
      };
    };

    // 1. Fast path: probe last known port first
    const primaryHit = await probeBridgePort(currentHttpPort, 350);
    if (primaryHit) {
      return applyHit(primaryHit);
    }

    // 2. Parallel fallback scan across remaining ports
    const fallbackPorts = [];
    for (let p = DEFAULT_BRIDGE_PORT; p < DEFAULT_BRIDGE_PORT + PORT_SCAN_RANGE; p++) {
      if (p !== currentHttpPort) {
        fallbackPorts.push(p);
      }
    }
    const results = await Promise.all(fallbackPorts.map((p) => probeBridgePort(p, 350)));
    const firstHit = results.find((r) => r !== null);
    if (firstHit) {
      return applyHit(firstHit);
    }

    scheduleBridgeReconnectAlarm();
    return { connected: false, port: currentHttpPort, ws_connected: false };
  })();

  try {
    return await _activeHealthCheckPromise;
  } finally {
    _activeHealthCheckPromise = null;
  }
}

/**
 * Send download/analyze request to MediaForge desktop app
 * Uses WebSocket for sub-millisecond zero-latency transfer with HTTP fallback
 */
async function sendToMediaForge(payload) {
  await ensureSessionHydrated();
  // 1. Try sending via WebSocket first for sub-millisecond transfer
  if (bridgeWs && bridgeWs.readyState === WebSocket.OPEN) {
    try {
      bridgeWs.send(JSON.stringify(payload));
      return { success: true, via: "websocket" };
    } catch (wsErr) {
      console.debug("[MediaForge] WebSocket send failed, falling back to HTTP:", wsErr);
    }
  }

  // 2. Fall back to HTTP POST if WebSocket is disconnected or connecting
  const endpoint = payload && payload.action === "focus" ? "/api/focus" : "/api/download";
  for (let attempt = 0; attempt < 2; attempt++) {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 1500);
    try {
      const resp = await fetch(`http://127.0.0.1:${currentHttpPort}${endpoint}`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-MediaForge-Client": detectBrowserClientName()
        },
        body: JSON.stringify(payload),
        signal: controller.signal
      });
      if (resp.ok) {
        // Re-establish 0ms WebSocket bridge in background after MV3 SW wake-up
        if (!bridgeWsConnected) {
          initWebSocketBridge(currentWsPort);
        }
        return await resp.json();
      }
      return { success: false, error: `HTTP ${resp.status}` };
    } catch (err) {
      if (attempt === 0) {
        const health = await checkBridgeHealth();
        if (!health.connected) break;
      }
    } finally {
      clearTimeout(timeoutId);
    }
  }
  return { success: false, error: "MediaForge desktop app is not running. Please start MediaForge." };
}

const activeFormatQueries = new Map();

/**
 * Query MediaForge desktop bridge for available video quality ladder
 * Uses POST /api/formats with captured request headers and automatic port discovery fallback.
 */
async function getVideoFormatsFromBridge(url, pageUrl) {
  await ensureSessionHydrated();
  const cacheKey = String(url || pageUrl || "").split("&list=")[0].split("#")[0].trim();
  if (cacheKey && activeFormatQueries.has(cacheKey)) {
    return await activeFormatQueries.get(cacheKey);
  }

  const queryPromise = (async () => {
    try {
      const reqHeaders = Object.assign(
        {},
        capturedRequestHeaders.get(url) || capturedRequestHeaders.get(pageUrl) || {}
      );
      if (pageUrl && !reqHeaders["Referer"] && !reqHeaders["referer"]) {
        reqHeaders["Referer"] = pageUrl;
        try {
          reqHeaders["Origin"] = new URL(pageUrl).origin;
        } catch (e) {}
      }
      if (
        typeof navigator !== "undefined" &&
        navigator.userAgent &&
        !reqHeaders["User-Agent"] &&
        !reqHeaders["user-agent"]
      ) {
        reqHeaders["User-Agent"] = navigator.userAgent;
      }

      const body = JSON.stringify({
        url: url || "",
        page_url: pageUrl || "",
        request_headers: reqHeaders,
      });

      for (let attempt = 0; attempt < 2; attempt++) {
        try {
          const resp = await fetch(`http://127.0.0.1:${currentHttpPort}/api/formats`, {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "X-MediaForge-Client": detectBrowserClientName(),
            },
            cache: "no-store",
            body,
          });
          if (resp.ok) {
            return await resp.json();
          }
          break;
        } catch (err) {
          if (attempt === 0) {
            const health = await checkBridgeHealth();
            if (!health.connected) break;
          }
        }
      }
    } catch (err) {
      // Desktop bridge not running or network error
    } finally {
      setTimeout(() => {
        if (cacheKey) activeFormatQueries.delete(cacheKey);
      }, 3000);
    }
    return { success: false, formats: [], count: 0 };
  })();

  if (cacheKey) {
    activeFormatQueries.set(cacheKey, queryPromise);
  }
  return await queryPromise;
}

async function extractNetscapeCookies(url) {
  try {
    if (!chrome.cookies || !chrome.cookies.getAll || !url) return "";
    if (!url.startsWith("http://") && !url.startsWith("https://")) return "";
    let u;
    try {
      u = new URL(url);
    } catch (e) {
      return "";
    }
    const domain = (u.hostname || "").replace(/^www\./, "");
    if (!domain) return "";

    let cookies = [];
    // Query by exact URL FIRST so Chrome returns ALL matching cookies including parent-domain
    // session cookies (e.g. .officeapps.live.com, .live.com, .google.com, .gov.kh)!
    try {
      cookies = await new Promise((resolve) => {
        chrome.cookies.getAll({ url: url }, (result) => {
          if (chrome.runtime.lastError) {
            void chrome.runtime.lastError;
            resolve([]);
          } else {
            resolve(result || []);
          }
        });
      });
    } catch (e) {}

    if (!cookies || cookies.length === 0) {
      try {
        cookies = await new Promise((resolve) => {
          chrome.cookies.getAll({ domain: domain }, (result) => {
            if (chrome.runtime.lastError) {
              void chrome.runtime.lastError;
              resolve([]);
            } else {
              resolve(result || []);
            }
          });
        });
      } catch (e) {}
    }

    if (!cookies || cookies.length === 0) return "";
    const lines = ["# Netscape HTTP Cookie File", "# https://curl.se/docs/http-cookies.html"];
    for (const c of cookies) {
      let dom = c.domain || "";
      const isHostOnly = Boolean(c.hostOnly);
      let initialDot = "FALSE";
      if (!isHostOnly) {
        if (!dom.startsWith(".")) {
          dom = "." + dom;
        }
        initialDot = "TRUE";
      } else {
        if (dom.startsWith(".")) {
          dom = dom.slice(1);
        }
        initialDot = "FALSE";
      }
      if (c.httpOnly) {
        dom = "#HttpOnly_" + dom;
      }
      const path = c.path || "/";
      const secure = c.secure ? "TRUE" : "FALSE";
      const expires = c.expirationDate ? Math.round(c.expirationDate) : Math.round(Date.now() / 1000) + 86400 * 30;
      lines.push(`${dom}\t${initialDot}\t${path}\t${secure}\t${expires}\t${c.name}\t${c.value}`);
    }
    return lines.join("\n") + "\n";
  } catch (e) {
    return "";
  }
}

/**
 * Message handler for content scripts and popup UI
 */
chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
  const tabId = sender.tab ? sender.tab.id : request.tabId;

  if (request.action === "GET_TAB_MEDIA") {
    ensureSessionHydrated().then(() => {
      const list = tabMediaStore.get(tabId) || [];
      const tabTitle = (sender.tab && sender.tab.title) ? sender.tab.title : "";
      const tabUrl = (sender.tab && sender.tab.url) ? sender.tab.url : "";
      sendResponse({ media: list, tabTitle: tabTitle, tabUrl: tabUrl });
    });
    return true;
  }

  if (request.action === "CLEAR_TAB_MEDIA") {
    const targetTabId = tabId >= 0 ? tabId : (sender.tab ? sender.tab.id : -1);
    ensureSessionHydrated().then(() => {
      if (targetTabId >= 0) {
        if (tabMediaStore.delete(targetTabId)) {
          schedulePersistTabMedia(true);
        }
        updateBadge(targetTabId, 0);
      }
      sendResponse({ success: true });
    });
    return true;
  }

  if (request.action === "GET_TAB_TITLE") {
    if (sender.tab && sender.tab.title) {
      sendResponse({ title: sender.tab.title, url: sender.tab.url || "" });
      return true;
    }
    const targetTabId = tabId >= 0 ? tabId : (sender.tab ? sender.tab.id : -1);
    if (targetTabId >= 0) {
      chrome.tabs.get(targetTabId, (tab) => {
        if (chrome.runtime.lastError || !tab) {
          sendResponse({ title: "", url: "" });
        } else {
          sendResponse({ title: tab.title || "", url: tab.url || "" });
        }
      });
      return true;
    }
    sendResponse({ title: "", url: "" });
    return true;
  }

  if (request.action === "GET_VIDEO_FORMATS") {
    const rawUrl = (request.url || "").toLowerCase();
    if (
      rawUrl.includes("accounts.youtube.com") ||
      rawUrl.includes("accounts.google.com") ||
      rawUrl.includes("rotatecookiespage") ||
      rawUrl.includes("doubleclick.net")
    ) {
      sendResponse({ success: false, formats: [], count: 0 });
      return true;
    }

    getVideoFormatsFromBridge(request.url, request.page_url).then((res) => {
      if (res && res.success && Array.isArray(res.formats) && res.formats.length > 0) {
        if (tabId) {
          updateBadge(tabId, res.formats.length);
        }
      }
      sendResponse(res);
    }).catch(() => {
      sendResponse({ success: false, formats: [], count: 0 });
    });
    return true;
  }

  if (request.action === "CHECK_BRIDGE") {
    checkBridgeHealth().then(status => sendResponse(status));
    return true;
  }

  if (request.action === "GET_ACTIVE_DOWNLOADS") {
    sendResponse({ downloads: Array.from(latestDownloads.values()), ws_connected: bridgeWsConnected });
    return true;
  }

  if (request.action === "SEND_DOWNLOAD") {
    (async () => {
      const payload = request.payload || {};
      const targetUrl = payload.url || payload.page_url || "";
      if (targetUrl.startsWith("http")) {
        try {
          const netscape = await Promise.race([
            extractNetscapeCookies(targetUrl),
            new Promise((resolve) => setTimeout(() => resolve(""), 300)),
          ]);
          if (netscape) {
            payload.netscape_cookies = netscape;
          }
        } catch (e) {}

        const reqHeaders = Object.assign({}, capturedRequestHeaders.get(payload.url) || {});
        if (payload.page_url && !reqHeaders["Referer"] && !reqHeaders["referer"]) {
          reqHeaders["Referer"] = payload.page_url;
          try {
            reqHeaders["Origin"] = new URL(payload.page_url).origin;
          } catch (e) {}
        }
        if (typeof navigator !== "undefined" && navigator.userAgent && !reqHeaders["User-Agent"] && !reqHeaders["user-agent"]) {
          reqHeaders["User-Agent"] = navigator.userAgent;
        }
        payload.request_headers = Object.assign(reqHeaders, payload.request_headers || {});
      }
      const res = await sendToMediaForge(payload);
      sendResponse(res);
    })();
    return true;
  }

  if (request.action === "REGISTER_PAGE_VIDEO") {
    // Video found directly inside DOM by content script (<video src=...>)
    if (request.media && tabId) {
      addMediaForTab(tabId, request.media);
    }
    sendResponse({ success: true });
    return true;
  }

  if (request.action === "GET_INTERCEPTION_STATUS") {
    sendResponse({ enabled: interceptBrowserDownloads });
    return true;
  }

  if (request.action === "SET_INTERCEPTION_STATUS") {
    interceptBrowserDownloads = Boolean(request.enabled);
    if (chrome.storage && chrome.storage.local) {
      chrome.storage.local.set({ interceptBrowserDownloads }, () => {
        void chrome.runtime.lastError;
      });
    }
    sendResponse({ success: true, enabled: interceptBrowserDownloads });
    return true;
  }
});

// Generic file extensions list for automatic IDM-style download takeover
const INTERCEPT_EXTENSIONS = new Set([
  // Disk images & ISOs & VMs
  "iso", "img", "bin", "dmg", "vhd", "vhdx", "qcow2", "vdi",
  // Documents & eBooks
  "pdf", "epub", "mobi", "azw3", "doc", "docx", "xls", "xlsx", "ppt", "pptx",
  // Archives & Compressed
  "zip", "rar", "7z", "tar", "gz", "bz2", "xz", "tgz", "zst", "cab", "lzma", "arc",
  // Executables & Installers & System packages
  "exe", "msi", "msu", "apk", "appx", "msix", "deb", "rpm", "pkg", "jar",
  // Video & Audio direct files
  "mp4", "mkv", "webm", "avi", "mov", "wmv", "flv", "m4v", "ts",
  "mp3", "flac", "wav", "m4a", "aac", "ogg", "opus", "wma"
]);

const MIME_TO_EXT = {
  "application/pdf": "pdf",
  "application/zip": "zip",
  "application/x-zip-compressed": "zip",
  "application/x-rar-compressed": "rar",
  "application/vnd.rar": "rar",
  "application/x-7z-compressed": "7z",
  "application/x-iso9660-image": "iso",
  "application/x-apple-diskimage": "dmg",
  "application/x-msdownload": "exe",
  "application/x-msdos-program": "exe",
  "application/vnd.microsoft.portable-executable": "exe",
  "application/x-msi": "msi",
  "application/vnd.android.package-archive": "apk",
  "application/x-debian-package": "deb",
  "application/x-redhat-package-manager": "rpm",
  "application/epub+zip": "epub"
};

let interceptBrowserDownloads = true;

// Load setting from storage
if (typeof chrome !== "undefined" && chrome.storage && chrome.storage.local) {
  chrome.storage.local.get(["interceptBrowserDownloads"], (res) => {
    if (chrome.runtime.lastError) {
      void chrome.runtime.lastError;
      return;
    }
    if (res && typeof res.interceptBrowserDownloads === "boolean") {
      interceptBrowserDownloads = res.interceptBrowserDownloads;
    }
  });
}

// Set of download IDs currently being intercepted to prevent duplicate handling
const handledDownloadIds = new Set();

function extractFileExtension(filename, finalUrl, initialUrl, mimeType) {
  // 1. Inspect suggested filename (Chrome determines this after following all 301/302/303 redirects and Content-Disposition)
  if (filename && filename.includes(".")) {
    const parts = filename.split(/[/\\]/).pop().split(".");
    if (parts.length > 1) {
      const ext = parts.pop().toLowerCase().replace(/[^a-z0-9]/g, "");
      if (ext && ext.length <= 10) return ext;
    }
  }

  // 2. Inspect final resolved URL after redirects (e.g. GitHub CDN releases/.../GitHubDesktopSetup-x64.exe)
  if (finalUrl) {
    try {
      const p = new URL(finalUrl).pathname;
      if (p.includes(".")) {
        const parts = p.split("/").pop().split(".");
        if (parts.length > 1) {
          const ext = parts.pop().toLowerCase().replace(/[^a-z0-9]/g, "");
          if (ext && ext.length <= 10) return ext;
        }
      }
    } catch (e) {}
  }

  // 3. Inspect initial URL
  if (initialUrl) {
    try {
      const p = new URL(initialUrl).pathname;
      if (p.includes(".")) {
        const parts = p.split("/").pop().split(".");
        if (parts.length > 1) {
          const ext = parts.pop().toLowerCase().replace(/[^a-z0-9]/g, "");
          if (ext && ext.length <= 10) return ext;
        }
      }
    } catch (e) {}
  }

  // 4. Fallback to MIME type mapping
  if (mimeType && MIME_TO_EXT[mimeType.toLowerCase()]) {
    return MIME_TO_EXT[mimeType.toLowerCase()];
  }

  return "";
}

/**
 * Return true for single-use / WOPI / authenticated in-browser document export endpoints
 * (e.g. Microsoft Word/Excel/PowerPoint Online request.pdf, Google Docs /export, Gmail/Outlook
 * attachments) where cancelling the browser's live HTTP stream invalidates the one-time server
 * token and causes HTTP 404/403 when re-requested externally. Let the browser finish these natively.
 */
function shouldBypassBrowserTakeover(downloadItem, finalUrl, initialUrl) {
  const candidates = [finalUrl, initialUrl].filter(Boolean);
  for (const raw of candidates) {
    try {
      const parsed = new URL(raw);
      const host = (parsed.hostname || "").toLowerCase();
      const path = (parsed.pathname || "").toLowerCase();
      const query = (parsed.search || "").toLowerCase();

      if (host === "localhost" || host === "127.0.0.1" || host === "::1") {
        return true;
      }
      if (
        host.endsWith(".officeapps.live.com") ||
        host === "officeapps.live.com" ||
        host.endsWith(".attachments.office.net") ||
        host === "attachments.office.net" ||
        host === "mail-attachment.googleusercontent.com" ||
        host === "mail.google.com" ||
        host === "outlook.live.com" ||
        host === "outlook.office.com" ||
        host === "outlook.office365.com"
      ) {
        return true;
      }
      if (
        (host === "docs.google.com" || host.endsWith(".docs.google.com")) &&
        (path.includes("/export") || query.includes("format=pdf") || query.includes("exportformat="))
      ) {
        return true;
      }
      if (
        query.includes("wopisrc=") ||
        query.includes("downloadpdf") ||
        path.endsWith("/request.pdf")
      ) {
        return true;
      }
    } catch (e) {}
  }
  return false;
}

async function buildTakeoverPayload(downloadItem) {
  const initialUrl = downloadItem.url || "";
  const finalUrl = downloadItem.finalUrl || initialUrl;
  const targetUrl = finalUrl || initialUrl;
  const filename = downloadItem.filename || "";

  let netscape = "";
  try {
    netscape = await extractNetscapeCookies(targetUrl);
  } catch (e) {}

  const cleanName = filename ? filename.split(/[/\\]/).pop() : "";
  const reqHeaders = Object.assign(
    {},
    capturedRequestHeaders.get(targetUrl) || capturedRequestHeaders.get(initialUrl) || {}
  );
  if (downloadItem.referrer && !reqHeaders["Referer"]) {
    reqHeaders["Referer"] = downloadItem.referrer;
  }
  if (typeof navigator !== "undefined" && navigator.userAgent && !reqHeaders["User-Agent"]) {
    reqHeaders["User-Agent"] = navigator.userAgent;
  }

  const fileSize =
    (typeof downloadItem.fileSize === "number" && downloadItem.fileSize > 0)
      ? downloadItem.fileSize
      : ((typeof downloadItem.totalBytes === "number" && downloadItem.totalBytes > 0) ? downloadItem.totalBytes : null);

  return {
    action: "download",
    url: targetUrl,
    final_url: finalUrl,
    initial_url: initialUrl,
    title: cleanName || "",
    display_title: cleanName || "",
    filesize: fileSize,
    mime: downloadItem.mime || "",
    page_url: downloadItem.referrer || "",
    netscape_cookies: netscape || "",
    request_headers: reqHeaders,
    auto_start: true,
  };
}

function cancelAndEraseBrowserDownload(downloadId) {
  const eraseLater = () => {
    setTimeout(() => {
      try {
        const eraseResult = chrome.downloads.erase({ id: downloadId }, () => {
          if (chrome.runtime && chrome.runtime.lastError) void chrome.runtime.lastError;
          handledDownloadIds.delete(downloadId);
        });
        if (eraseResult && typeof eraseResult.then === "function") {
          eraseResult.finally(() => handledDownloadIds.delete(downloadId));
        }
      } catch (e) {
        handledDownloadIds.delete(downloadId);
      }
    }, 600);
  };

  try {
    const cancelResult = chrome.downloads.cancel(downloadId, () => {
      if (chrome.runtime && chrome.runtime.lastError) void chrome.runtime.lastError;
      eraseLater();
    });
    if (cancelResult && typeof cancelResult.then === "function") {
      cancelResult.then(eraseLater, eraseLater);
    }
  } catch (e) {
    handledDownloadIds.delete(downloadId);
  }
}

// IDM-style browser download interception: take over browser file downloads.
// 1. Chromium (Brave, Chrome, Edge, Opera, Vivaldi): hook onDeterminingFilename
//    because it fires AFTER HTTP redirects and Content-Disposition parsing.
// 2. Firefox (Mozilla Firefox, Zen, Waterfox, Floorp): onDeterminingFilename does not exist,
//    so fall back to chrome.downloads.onCreated.
if (typeof chrome !== "undefined" && chrome.downloads && chrome.downloads.onDeterminingFilename) {
  chrome.downloads.onDeterminingFilename.addListener((downloadItem, suggest) => {
    try {
      if (!interceptBrowserDownloads) {
        suggest();
        return;
      }
      if (!downloadItem || !downloadItem.id) {
        suggest();
        return;
      }
      if (handledDownloadIds.has(downloadItem.id)) {
        suggest();
        return;
      }

      const initialUrl = downloadItem.url || "";
      const finalUrl = downloadItem.finalUrl || initialUrl;
      const targetUrl = finalUrl || initialUrl;

      if (!targetUrl || (!targetUrl.startsWith("http://") && !targetUrl.startsWith("https://"))) {
        suggest();
        return;
      }

      if (shouldBypassBrowserTakeover(downloadItem, finalUrl, initialUrl)) {
        suggest();
        return;
      }

      // Check if target filename, resolved URL, or MIME type matches supported generic file extensions
      const filename = downloadItem.filename || "";
      const mimeType = downloadItem.mime || "";
      const ext = extractFileExtension(filename, finalUrl, initialUrl, mimeType);

      if (!ext || !INTERCEPT_EXTENSIONS.has(ext)) {
        // Not a monitored generic file extension; allow Chrome to download natively
        suggest();
        return;
      }

      // Mark this download ID as handled
      handledDownloadIds.add(downloadItem.id);

      // Asynchronous takeover: check desktop app and pass download
      (async () => {
        try {
          const bridgeStatus = await checkBridgeHealth();
          if (!bridgeStatus || !bridgeStatus.connected) {
            // MediaForge desktop is not running; resume native Chrome download immediately
            suggest();
            handledDownloadIds.delete(downloadItem.id);
            return;
          }

          const payload = await buildTakeoverPayload(downloadItem);
          const res = await sendToMediaForge(payload);

          if (res && res.success) {
            // Desktop successfully queued the download!
            // First satisfy the onDeterminingFilename suggest() callback so Chrome does not log an unhandled error
            suggest();
            // Cancel native Chrome download so Chrome does not write a duplicate file to disk
            cancelAndEraseBrowserDownload(downloadItem.id);
          } else {
            // Desktop rejected or errored; let Chrome resume native download
            suggest();
            handledDownloadIds.delete(downloadItem.id);
          }
        } catch (innerErr) {
          console.error("[MediaForge] Error during download takeover:", innerErr);
          suggest();
          handledDownloadIds.delete(downloadItem.id);
        }
      })();

      // Returning true tells Chrome that suggest() is handled asynchronously
      return true;
    } catch (err) {
      console.error("[MediaForge] Error in onDeterminingFilename listener:", err);
      try {
        suggest();
      } catch (e) {}
      if (downloadItem && downloadItem.id) {
        handledDownloadIds.delete(downloadItem.id);
      }
    }
  });
} else if (typeof chrome !== "undefined" && chrome.downloads && chrome.downloads.onCreated) {
  // Firefox fallback download takeover via downloads.onCreated
  chrome.downloads.onCreated.addListener((downloadItem) => {
    try {
      if (!interceptBrowserDownloads || !downloadItem || !downloadItem.id) return;
      if (handledDownloadIds.has(downloadItem.id)) return;
      if (downloadItem.state === "complete" || downloadItem.state === "interrupted") return;

      const initialUrl = downloadItem.url || "";
      const finalUrl = downloadItem.finalUrl || initialUrl;
      const targetUrl = finalUrl || initialUrl;
      if (!targetUrl || (!targetUrl.startsWith("http://") && !targetUrl.startsWith("https://"))) {
        return;
      }

      if (shouldBypassBrowserTakeover(downloadItem, finalUrl, initialUrl)) {
        return;
      }

      const filename = downloadItem.filename || "";
      const mimeType = downloadItem.mime || "";
      const ext = extractFileExtension(filename, finalUrl, initialUrl, mimeType);
      if (!ext || !INTERCEPT_EXTENSIONS.has(ext)) {
        return;
      }

      handledDownloadIds.add(downloadItem.id);
      (async () => {
        try {
          const bridgeStatus = await checkBridgeHealth();
          if (!bridgeStatus || !bridgeStatus.connected) {
            handledDownloadIds.delete(downloadItem.id);
            return;
          }

          const payload = await buildTakeoverPayload(downloadItem);
          const res = await sendToMediaForge(payload);
          if (res && res.success) {
            cancelAndEraseBrowserDownload(downloadItem.id);
          } else {
            handledDownloadIds.delete(downloadItem.id);
          }
        } catch (innerErr) {
          console.error("[MediaForge] Error during Firefox download takeover:", innerErr);
          handledDownloadIds.delete(downloadItem.id);
        }
      })();
    } catch (err) {
      console.error("[MediaForge] Error in Firefox downloads.onCreated listener:", err);
      if (downloadItem && downloadItem.id) {
        handledDownloadIds.delete(downloadItem.id);
      }
    }
  });
}

function isLikelyMediaOrSupportedUrl(rawUrl) {
  if (!rawUrl || (!rawUrl.startsWith("http://") && !rawUrl.startsWith("https://"))) {
    return false;
  }
  try {
    const parsed = new URL(rawUrl);
    const host = (parsed.hostname || "").toLowerCase();
    const path = (parsed.pathname || "").toLowerCase();

    // Direct media or downloadable file extensions
    if (MEDIA_EXTENSIONS.some((ext) => path.endsWith(ext))) {
      return true;
    }
    const ext = extractFileExtension("", rawUrl, rawUrl, "");
    if (ext && INTERCEPT_EXTENSIONS.has(ext)) {
      return true;
    }

    // Known video / social / media platforms where Analyze makes sense on toolbar click
    const mediaHosts = [
      "youtube.com", "youtu.be", "tiktok.com", "facebook.com", "fb.watch",
      "instagram.com", "twitter.com", "x.com", "vimeo.com", "twitch.tv",
      "dailymotion.com", "bilibili.com", "reddit.com", "soundcloud.com",
      "pinterest.com", "threads.net", "threads.com", "xiaohongshu.com",
      "flickreels.net", "kisskh.", "sabayflix.net", "dramabox.", "rumble.com",
      "kick.com", "linkedin.com", "t.me"
    ];
    return mediaHosts.some((h) => host === h || host.endsWith("." + h) || host.includes(h));
  } catch (e) {
    return false;
  }
}

// Restore persisted MV3 session state & initialize bridge connection
ensureSessionHydrated().then(() => checkBridgeHealth());

// Toolbar action click listener (matches IDM: toggles on-page panel & focuses desktop app cleanly)
if (typeof chrome !== "undefined" && chrome.action && chrome.action.onClicked) {
  chrome.action.onClicked.addListener(async (tab) => {
    await ensureSessionHydrated();
    const tabUrl = (tab && tab.url) ? tab.url : "";
    const tabTitle = (tab && tab.title) ? tab.title : "";
    const hasTabId = tab && typeof tab.id === "number" && tab.id >= 0;

    // 1. If viewing a webpage, toggle the on-page floating download panel
    if (hasTabId) {
      safeSendTabMessage(tab.id, { action: "TOGGLE_FLOATING_PANEL" }, tabUrl);
    }

    // 2. Only auto-analyze if the tab actually has sniffed media or is a supported media/file URL.
    //    On internal pages (chrome://, about:) or non-media pages (e.g. Google Search),
    //    just bring MediaForge Desktop to front cleanly without popping an "Unsupported URL" error.
    const detectedForTab = hasTabId ? (tabMediaStore.get(tab.id) || []) : [];
    const shouldAnalyze = detectedForTab.length > 0 || isLikelyMediaOrSupportedUrl(tabUrl);

    try {
      if (shouldAnalyze) {
        await sendToMediaForge({
          url: tabUrl,
          page_url: tabUrl,
          title: tabTitle,
          action: "analyze",
          auto_start: false,
        });
      } else {
        await sendToMediaForge({
          action: "focus",
        });
      }
    } catch (e) {}
  });
}



