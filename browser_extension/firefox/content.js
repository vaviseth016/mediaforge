/**
 * MediaForge Video Downloader - Content Script & Floating Video Download Panel
 *
 * Injects IDM-style floating download panel above active HTML5 video players,
 * automatically listing all available quality streams (1080p 60fps, 720p 60fps, 480p, etc.)
 * so users can click and choose their preferred resolution.
 */

(function () {
  "use strict";

  // Prevent multiple injections
  if (window.__MEDIAFORGE_INJECTED__) return;
  window.__MEDIAFORGE_INJECTED__ = true;

  if (typeof globalThis.chrome === "undefined" && typeof globalThis.browser !== "undefined") {
    globalThis.chrome = globalThis.browser;
  }

  // === PERFORMANCE: Skip injection in iframes that are known ad/tracking networks ===
  if (window !== window.top) {
    try {
      const host = (window.location.hostname || "").toLowerCase();
      if (
        host.includes("googlead") ||
        host.includes("doubleclick") ||
        host.includes("googlesyndication") ||
        host.includes("criteo") ||
        host.includes("adnxs") ||
        host.includes("amazon-adsystem") ||
        host.includes("facebook.com") ||
        host.includes("clarity.ms") ||
        host.includes("hotjar") ||
        host.includes("analytics") ||
        host.includes("telemetry") ||
        host.includes("tracker")
      ) {
        return;
      }
    } catch (e) {
      return;
    }
  }

  let activeVideoElement = null;
  let floatingRoot = null;
  let detectedStreams = [];
  let detectedFormats = [];
  let isPanelOpen = false;
  let lastFetchedUrl = "";
  let formatFetchInProgress = false;
  let cachedTabTitle = "";
  let currentTrackedUrl = window.location.href;
  let currentVideoPermalink = "";
  let lastActiveVideoSrc = "";
  let lastRenderedKey = "";

  // === IDM-STYLE DRAGGABLE POSITION STATE ===
  let userPillPos = null; // { corner: "top-right"|"top-left"|"bottom-right"|"bottom-left", offsetX: number, offsetY: number }
  let isDragging = false;
  let dragHasMoved = false;
  let suppressClick = false;

  function loadSavedPillPosition(callback) {
    try {
      if (typeof chrome !== "undefined" && chrome.storage && chrome.storage.local) {
        chrome.storage.local.get(["mf_pill_pos"], (res) => {
          if (chrome.runtime.lastError) {
            void chrome.runtime.lastError;
            if (callback) callback(null);
            return;
          }
          if (res && res.mf_pill_pos && typeof res.mf_pill_pos === "object") {
            userPillPos = res.mf_pill_pos;
            if (floatingRoot) {
              updatePanelPosition();
            }
            if (callback) callback(userPillPos);
            return;
          }
          if (callback) callback(null);
        });
        return;
      }
    } catch (e) {}
    if (callback) callback(null);
  }

  function savePillPosition(pos) {
    userPillPos = pos;
    try {
      if (typeof chrome !== "undefined" && chrome.storage && chrome.storage.local) {
        chrome.storage.local.set({ mf_pill_pos: pos }, () => {
          if (chrome.runtime.lastError) void chrome.runtime.lastError;
        });
      }
    } catch (e) {}
  }

  // === PERFORMANCE: Debounce/throttle utilities ===
  let _scanTimer = null;
  let _titleTimer = null;
  let _panelTimer = null;
  let ensureScrollListenersAttached = () => {};
  const _videoObservers = new WeakMap(); // Track per-video MutationObservers for cleanup

  function debouncedScan() {
    if (_scanTimer) return; // Already scheduled
    _scanTimer = setTimeout(() => {
      _scanTimer = null;
      scanForMediaElements();
    }, 400);
  }

  function throttledTitleUpdate() {
    if (_titleTimer) return;
    _titleTimer = setTimeout(() => {
      _titleTimer = null;
      updateHeaderTitle();
    }, 300);
  }

  function throttledPanelUpdate() {
    if (_panelTimer) return;
    _panelTimer = setTimeout(() => {
      _panelTimer = null;
      updatePanelContent();
    }, 300);
  }

  // Application icon URL (matches MediaForge desktop app icon)
  const APP_ICON_URL = (typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.getURL)
    ? chrome.runtime.getURL("icons/icon32.png")
    : "";

  const DL_ICON_SVG = `<svg class="mf-action-icon" viewBox="0 0 16 16" fill="currentColor"><path d="M8 11.5l-3.5-3.5h2V3h3v5h2L8 11.5zm-5 2h10v1.5H3v-1.5z"/></svg>`;

  function getQualityBadge(label, quality) {
    const str = `${label || ""} ${quality || ""}`.toLowerCase();
    if (str.includes("2160") || str.includes("4k")) return { text: "4K", cls: "mf-badge-4k" };
    if (str.includes("1440") || str.includes("2k")) return { text: "2K", cls: "mf-badge-2k" };
    if (str.includes("1080")) return { text: "1080p", cls: "mf-badge-1080" };
    if (str.includes("720")) return { text: "720p", cls: "mf-badge-720" };
    if (str.includes("480")) return { text: "480p", cls: "mf-badge-sd" };
    if (str.includes("360")) return { text: "360p", cls: "mf-badge-sd" };
    if (str.includes("ts")) return { text: "TS", cls: "mf-badge-ts" };
    if (str.includes("mp4")) return { text: "MP4", cls: "mf-badge-mp4" };
    if (str.includes("audio")) return { text: "AUDIO", cls: "mf-badge-audio" };
    return { text: "HD", cls: "mf-badge-hd" };
  }

  function safeSendMessage(message, callback) {
    try {
      if (typeof chrome === "undefined" || !chrome.runtime || !chrome.runtime.id || !chrome.runtime.sendMessage) return;
      const p = chrome.runtime.sendMessage(message, (response) => {
        if (chrome.runtime.lastError) {
          void chrome.runtime.lastError.message;
          return;
        }
        if (typeof callback === "function") {
          callback(response);
        }
      });
      if (p && typeof p.catch === "function") {
        p.catch(() => {});
      }
    } catch (e) {
      // Suppress extension context invalidated on extension reload
    }
  }

  /**
   * Extract playback duration from HTML5 video element on page
   */
  function getVideoDuration() {
    let video = activeVideoElement;
    if (!video || !isFinite(video.duration) || video.duration <= 0) {
      const allVideos = Array.from(document.querySelectorAll("video"));
      video = allVideos.find((v) => isFinite(v.duration) && v.duration > 0) || video;
    }
    if (video && isFinite(video.duration) && video.duration > 0) {
      return video.duration;
    }
    return 0;
  }

  /**
   * Format duration in seconds to IDM-style string:
   * e.g. 6480s -> "1 hours 48 min"
   * e.g. 270s  -> "4 min 30 sec"
   * e.g. 45s   -> "45 sec"
   */
  function formatDuration(seconds) {
    if (!seconds || !isFinite(seconds) || seconds <= 0) return "";
    const totalSecs = Math.round(seconds);
    const hours = Math.floor(totalSecs / 3600);
    const mins = Math.floor((totalSecs % 3600) / 60);
    const secs = totalSecs % 60;

    if (hours > 0) {
      return `${hours} hours ${mins} min`;
    }
    if (mins > 0) {
      return `${mins} min ${secs > 0 ? `${secs} sec` : ""}`.trim();
    }
    return `${secs} sec`;
  }

  const KNOWN_YTDL_DOMAINS = [
    "youtube.com", "youtu.be", "tiktok.com", "vimeo.com", "twitter.com", "x.com",
    "instagram.com", "facebook.com", "fb.watch", "reddit.com", "twitch.tv",
    "dailymotion.com", "bilibili.com", "soundcloud.com", "pinterest.com"
  ];

  /**
   * Return true when `url` is already a dedicated single-video / single-post page on a
   * known yt-dlp platform (YouTube, Facebook, TikTok, Instagram, X, Vimeo, Twitch, Reddit,
   * Bilibili, Dailymotion). On dedicated pages we lock to `url` instead of walking the DOM
   * into "Up Next / Suggested / Quoted" links or hijacking with preloaded/ad network streams.
   */
  function isDedicatedPlatformVideoPage(url) {
    try {
      const parsed = new URL(url || window.location.href);
      const host = parsed.hostname.toLowerCase();
      const path = parsed.pathname;

      if (host.includes("youtube.com") || host.includes("youtu.be")) {
        return Boolean(getYouTubeVideoIdFromUrl(parsed.href));
      }
      if (host.includes("fb.watch")) {
        return path.length > 1;
      }
      if (host.includes("facebook.com")) {
        if (/^\/reel\/[^/]+/i.test(path)) return true;
        if (/^\/share\/[rv]\/[^/]+/i.test(path)) return true;
        if (/\/videos\/\d+/i.test(path)) return true;
        if (path.startsWith("/watch") && parsed.searchParams.get("v")) return true;
        return false;
      }
      if (host.includes("tiktok.com")) {
        return /\/@[^/]+\/(video|photo)\/\d+/i.test(path) || /^\/t\/[^/]+/i.test(path);
      }
      if (host.includes("instagram.com")) {
        return /^\/(reel|reels|p|tv)\/[^/]+/i.test(path);
      }
      if (host.includes("x.com") || host.includes("twitter.com")) {
        return /^\/[^/]+\/status\/\d+/i.test(path) || /^\/i\/status\/\d+/i.test(path);
      }
      if (host.includes("vimeo.com")) {
        return /^\/\d+/.test(path) || /\/video\/\d+/i.test(path);
      }
      if (host.includes("twitch.tv")) {
        return /^\/videos\/\d+/i.test(path) || /\/clip\/[^/]+/i.test(path);
      }
      if (host.includes("reddit.com")) {
        return /\/comments\/[^/]+/i.test(path);
      }
      if (host.includes("bilibili.com")) {
        return /^\/video\/(BV|av)[^/]+/i.test(path) || /^\/bangumi\/play\/[^/]+/i.test(path);
      }
      if (host.includes("dailymotion.com")) {
        return /^\/video\/[^/]+/i.test(path);
      }
    } catch (e) {}
    return false;
  }

  /**
   * Extract a short unique video/post identifier from a dedicated platform URL (for matching
   * whether an enclosing <article> belongs to the current page vs a sibling reply/card).
   */
  function getDedicatedPlatformVideoId(url) {
    try {
      const parsed = new URL(url || window.location.href);
      const host = parsed.hostname.toLowerCase();
      const path = parsed.pathname;
      if (host.includes("youtube.com") || host.includes("youtu.be")) {
        return getYouTubeVideoIdFromUrl(parsed.href) || "";
      }
      if (host.includes("facebook.com")) {
        const m = path.match(/\/(?:reel|videos)\/([^/?#]+)/i);
        if (m) return m[1];
        return parsed.searchParams.get("v") || "";
      }
      if (host.includes("tiktok.com")) {
        const m = path.match(/\/(?:video|photo)\/(\d+)/i);
        return m ? m[1] : "";
      }
      if (host.includes("instagram.com")) {
        const m = path.match(/^\/(?:reel|reels|p|tv)\/([^/?#]+)/i);
        return m ? m[1] : "";
      }
      if (host.includes("x.com") || host.includes("twitter.com")) {
        const m = path.match(/\/status\/(\d+)/i);
        return m ? m[1] : "";
      }
    } catch (e) {}
    return "";
  }

  /**
   * Resolve the specific post/reel/short/video permalink URL for a given <video> element
   * when on a multi-video page or infinite-scroll feed (Facebook, TikTok, YouTube Feed, Instagram, X).
   *
   * IMPORTANT: On dedicated single-video pages (YouTube /watch?v=..., Facebook /reel/... /watch/?v=...,
   * TikTok /@user/video/..., Instagram /reel/... /p/..., X /status/..., Vimeo, Twitch, Reddit, Bilibili,
   * Dailymotion), NEVER walk up into player controls, "Up Next / Suggested" panels, or quoted tweets!
   */
  function resolveVideoPermalink(video) {
    const targetVideo = video || activeVideoElement;
    const host = (window.location.hostname || "").toLowerCase();
    const pageUrl = window.location.href;

    if (!targetVideo || !targetVideo.isConnected) {
      return pageUrl;
    }

    const isYouTube = host.includes("youtube.com") || host.includes("youtu.be");
    const isKnownPlatform = KNOWN_YTDL_DOMAINS.some((d) => host.includes(d));
    const isDedicatedPage = isDedicatedPlatformVideoPage(pageUrl);

    // 0. YouTube dedicated video pages (/watch?v=..., /shorts/..., /live/..., /embed/...):
    //    Always return the current video's canonical URL unless the <video> is explicitly inside
    //    a separate feed/recommendation preview card.
    if (isYouTube) {
      const previewCard = targetVideo.closest(
        "ytd-rich-item-renderer, ytd-video-renderer, ytd-grid-video-renderer, ytd-compact-video-renderer, ytd-reel-item-renderer, ytd-playlist-video-renderer"
      );
      const pageVideoId = getYouTubeVideoIdFromUrl(pageUrl);
      if (pageVideoId && !previewCard) {
        return pageUrl;
      }
      if (previewCard) {
        try {
          const cardLink = previewCard.querySelector(
            'a#thumbnail[href*="/watch?v="], a#video-title-link[href*="/watch?v="], a#video-title[href*="/watch?v="], a[href*="/shorts/"]'
          );
          if (cardLink && cardLink.href) {
            const abs = new URL(cardLink.href, pageUrl);
            if (abs.pathname.startsWith("/shorts/")) {
              const sid = abs.pathname.split("/shorts/")[1]?.split("/")[0]?.split("?")[0];
              if (sid) return `https://www.youtube.com/shorts/${sid}`;
            }
            const v = abs.searchParams.get("v");
            if (v) return `https://www.youtube.com/watch?v=${v}`;
          }
        } catch (e) {}
      }
      return pageUrl;
    }

    // 1. Direct non-blob video src on generic/non-yt-dlp sites ONLY.
    //    On known yt-dlp platforms (Facebook, TikTok, Instagram, X, Vimeo, Twitch, Reddit, Bilibili,
    //    Dailymotion), never return ephemeral or video-only CDN URLs instead of the post permalink.
    if (!isKnownPlatform) {
      const directSrc = targetVideo.currentSrc || targetVideo.src || "";
      if (directSrc && !directSrc.startsWith("blob:") && !directSrc.startsWith("data:")) {
        return directSrc;
      }

      // Check <source src="..."> inside <video>
      try {
        const sourceEl = targetVideo.querySelector("source[src]");
        const sourceSrc = sourceEl ? sourceEl.getAttribute("src") || "" : "";
        if (sourceSrc && !sourceSrc.startsWith("blob:") && !sourceSrc.startsWith("data:")) {
          return new URL(sourceSrc, pageUrl).href;
        }
      } catch (e) {}
    }

    // 2. Scope social media lookup strictly to the enclosing post/article card.
    const postContainer =
      targetVideo.closest(
        'article, [role="article"], [data-e2e="recommend-list-item-container"], [data-e2e="feed-item"]'
      ) || null;

    // 2a. On dedicated single-video pages (Facebook Watch/Reel, TikTok /@u/video/..., Instagram /reel/...,
    //     X /status/..., Vimeo, Twitch, Reddit, Bilibili, Dailymotion):
    //     - If the player is NOT inside a distinct post/article card (theater/single-player layout),
    //       lock immediately to `pageUrl` so we NEVER walk into "Next Reel / Suggested" links!
    //     - Even if wrapped in an <article> (e.g. X status page with a quoted tweet or Facebook single post),
    //       if that container already references the current page's video/status ID, lock to `pageUrl`!
    if (isDedicatedPage) {
      if (!postContainer) {
        return pageUrl;
      }
      const currentId = getDedicatedPlatformVideoId(pageUrl);
      if (currentId) {
        try {
          const allLinks = postContainer.querySelectorAll ? postContainer.querySelectorAll("a[href]") : [];
          for (const a of allLinks) {
            const h = (a.getAttribute && a.getAttribute("href")) || a.href || "";
            if (h.includes(currentId)) {
              return pageUrl;
            }
          }
        } catch (e) {}
      }
    }

    const stopNode = postContainer ? postContainer.parentElement : document.body;

    let node = targetVideo.parentElement;
    for (let depth = 0; node && node !== stopNode && node !== document.body && depth < 8; depth++, node = node.parentElement) {
      try {
        // Check data attributes on container
        const dataUrl =
          node.getAttribute("data-video-url") ||
          node.getAttribute("data-permalink") ||
          node.getAttribute("data-href") ||
          "";
        if (dataUrl && /^https?:\/\//i.test(dataUrl)) {
          return dataUrl;
        }

        // Site-specific permalink patterns inside the video's own post/card container
        if (host.includes("facebook.com") || host.includes("fb.watch")) {
          const fbLink = node.querySelector(
            'a[href*="/reel/"], a[href*="/videos/"], a[href*="/watch/?v="], a[href*="/watch?v="], a[href*="fb.watch/"]'
          );
          if (fbLink) {
            const href = fbLink.getAttribute("href") || "";
            if (href) {
              const abs = new URL(href, pageUrl);
              if (abs.pathname.includes("/reel/") || abs.pathname.includes("/videos/")) {
                return `${abs.origin}${abs.pathname}`;
              }
              if (abs.searchParams.get("v")) {
                return `${abs.origin}/watch/?v=${abs.searchParams.get("v")}`;
              }
              return abs.href;
            }
          }
        } else if (host.includes("tiktok.com")) {
          const ttLink = node.querySelector('a[href*="/@"][href*="/video/"], a[href*="/@"][href*="/photo/"]');
          if (ttLink && ttLink.href) {
            const abs = new URL(ttLink.href, pageUrl);
            return `${abs.origin}${abs.pathname}`;
          }
          // TikTok For You feed sometimes stores video ID in data-e2e or xgplayer container id
          const vidAttr =
            node.getAttribute("data-vid") ||
            node.getAttribute("data-video-id") ||
            (node.id && /^xgwrapper-\d+-(\d+)$/.exec(node.id)?.[1]) ||
            "";
          if (vidAttr && /^\d{15,22}$/.test(vidAttr)) {
            const authorEl = node.querySelector('a[href^="/@"]');
            const authorPath = authorEl ? (authorEl.getAttribute("href") || "").split("?")[0].replace(/\/$/, "") : "";
            if (authorPath && authorPath.startsWith("/@")) {
              return `https://www.tiktok.com${authorPath}/video/${vidAttr}`;
            }
          }
        } else if (host.includes("instagram.com")) {
          const igLink = node.querySelector('a[href*="/reel/"], a[href*="/reels/"], a[href*="/p/"], a[href*="/tv/"]');
          if (igLink && igLink.href) {
            const abs = new URL(igLink.href, pageUrl);
            return `${abs.origin}${abs.pathname}`;
          }
        } else if (host.includes("x.com") || host.includes("twitter.com")) {
          // Prefer the tweet's own timestamp permalink (wraps <time>) over any quoted-tweet link
          let xLink = null;
          const timeEl = node.querySelector('a[href*="/status/"] time');
          if (timeEl && typeof timeEl.closest === "function") {
            xLink = timeEl.closest('a[href*="/status/"]');
          }
          if (!xLink) {
            xLink = node.querySelector('a[href*="/status/"]');
          }
          if (xLink && xLink.href) {
            const abs = new URL(xLink.href, pageUrl);
            const m = abs.pathname.match(/^(\/[^/]+\/status\/\d+)/);
            if (m) return `${abs.origin}${m[1]}`;
          }
        }
      } catch (e) {}
    }

    return pageUrl;
  }

  const JUNK_TITLE_RE =
    /^(video|video player|embedded video|about:blank|untitled|download|downloads|playlist|master|index|stream|manifest|follow|like|share|comment|comments|sponsored|reels|related videos?|recommended|more videos?|third-party download services?|disclaimer|privacy policy|terms of service|sign in|log in|login|register|menu|navigation|search|home|advertisement|ads?|notice|warning|error|404)$/i;

  function isJunkTitle(raw) {
    const t = String(raw || "").replace(/\s+/g, " ").trim();
    if (!t || t.length < 2) return true;
    if (/^https?:\/\//i.test(t)) return true;
    if (JUNK_TITLE_RE.test(t)) return true;
    if (/\b(third-party download|cookie policy|privacy policy|terms of use)\b/i.test(t)) return true;
    return false;
  }

  /**
   * Extract a video-specific title from the DOM container around `video` when on a multi-video social feed.
   */
  function resolveVideoTitle(video) {
    const targetVideo = video || activeVideoElement;
    const host = (window.location.hostname || "").toLowerCase();
    const isSocialFeedHost =
      host.includes("tiktok.com") ||
      host.includes("facebook.com") ||
      host.includes("fb.watch") ||
      host.includes("instagram.com") ||
      host.includes("x.com") ||
      host.includes("twitter.com") ||
      host.includes("reddit.com");

    if (targetVideo && targetVideo.isConnected) {
      const aria = (targetVideo.getAttribute("aria-label") || targetVideo.getAttribute("title") || "").trim();
      if (aria && aria.length > 3 && !isJunkTitle(aria)) {
        return aria.replace(/\s+/g, " ").trim();
      }
      // Only walk ancestor containers for per-card captions on social feeds —
      // on movie/streaming/CDN pages, climbing ancestors hits unrelated sidebar/footer headings!
      if (!isSocialFeedHost) {
        return "";
      }
      const postCard =
        targetVideo.closest('article, [role="article"], [data-e2e="recommend-list-item-container"], [data-e2e="feed-item"]') ||
        null;
      const stopNode = postCard ? postCard.parentElement : document.body;
      let node = targetVideo.parentElement;
      for (let depth = 0; node && node !== stopNode && node !== document.body && depth < 8; depth++, node = node.parentElement) {
        try {
          const el =
            node.querySelector('[data-e2e="video-desc"], [data-e2e="browse-video-desc"]') ||
            node.querySelector('[data-testid="tweetText"]') ||
            node.querySelector("ytd-reel-player-header-renderer h2, #video-title, h1") ||
            (postCard ? node.querySelector('[dir="auto"]') : null);
          if (el && el.textContent) {
            const txt = el.textContent.replace(/\s+/g, " ").trim();
            if (txt && txt.length >= 3 && !isJunkTitle(txt)) {
              return txt.length > 110 ? txt.slice(0, 108) + "…" : txt;
            }
          }
        } catch (e) {}
      }
    }
    return "";
  }

  /**
   * Collect all distinct visible videos currently on the page (for multi-video pages & feeds).
   */
  function collectPageVideos() {
    const allVideos = Array.from(document.querySelectorAll("video"));
    const results = [];
    const seenUrls = new Set();

    allVideos.forEach((v, idx) => {
      if (!v.isConnected) return;
      const rect = v.getBoundingClientRect();
      if (rect.width < 120 || rect.height < 90) return;

      const rawUrl = resolveVideoPermalink(v);
      const url = cleanMediaUrl(rawUrl, false);
      const uniqueKey = url !== window.location.href ? url : `${url}#video-${idx + 1}`;
      if (seenUrls.has(uniqueKey)) return;
      seenUrls.add(uniqueKey);

      const perVideoTitle = resolveVideoTitle(v);
      const fallbackTitle = getCleanTitle();
      const title =
        perVideoTitle ||
        (allVideos.length > 1 ? `${fallbackTitle} (#${results.length + 1})` : fallbackTitle);
      const dur = isFinite(v.duration) && v.duration > 0 ? v.duration : 0;

      results.push({
        index: results.length + 1,
        url: url,
        title: title,
        duration: dur,
        durationStr: formatDuration(dur),
        isActive: v === activeVideoElement,
      });
    });

    return results;
  }

  /**
   * Extract clean media title from page meta tags, top frame, or background tab cache.
   * Handles cross-origin iframes, SPAs (Nuxt/Next), and strips common site suffixes.
   */
  function getCleanTitle(video) {
    const hostname = (window.location.hostname || "").toLowerCase();
    let rawTitle = "";

    // 1. YouTube: ALWAYS read live watch/shorts title FIRST (never let generic ancestor
    //    walks grab titles from sidebar recommendations or endscreen overlays!)
    if (hostname.includes("youtube.com") || hostname.includes("youtu.be")) {
      const ytTitleEl =
        document.querySelector("ytd-watch-metadata #title h1 yt-formatted-string") ||
        document.querySelector("h1.ytd-watch-metadata yt-formatted-string") ||
        document.querySelector("ytd-reel-video-renderer[is-active] h2.title yt-formatted-string") ||
        document.querySelector("ytd-reel-video-renderer[is-active] h2") ||
        document.querySelector("h1.title yt-formatted-string") ||
        document.querySelector("h1.ytd-watch-metadata") ||
        document.querySelector("ytd-video-primary-info-renderer h1.title");
      if (ytTitleEl && ytTitleEl.textContent?.trim()) {
        rawTitle = ytTitleEl.textContent.trim();
      } else if (document.title && !document.title.startsWith("http")) {
        rawTitle = document.title;
      }
    } else {
      rawTitle = resolveVideoTitle(video || activeVideoElement) || "";
    }

    // 2. TikTok: extract live video description / title element
    if (!rawTitle && hostname.includes("tiktok.com")) {
      const ttTitleEl =
        document.querySelector('[data-e2e="browse-video-desc"]') ||
        document.querySelector('[data-e2e="video-desc"]') ||
        document.querySelector('[data-e2e="user-post-item-desc"]');
      if (ttTitleEl && ttTitleEl.textContent?.trim()) {
        rawTitle = ttTitleEl.textContent.trim();
      } else if (document.title) {
        rawTitle = document.title;
      }
    }

    // 3. Other SPAs / streaming / CDN pages: prefer explicit media title, primary <h1>, or page <title>
    //    NEVER match random <h2>/<h3> sidebar/footer headings (e.g. "Third-Party Download Services").
    if (isJunkTitle(rawTitle)) {
      rawTitle = "";
      try {
        if (window.top && window.top.document) {
          const topDoc = window.top.document;
          const candidates = [
            topDoc.querySelector('.movie-title, .film-title, .video-title, .ep-name, .entry-title, h1.title, .vjs-title')?.textContent,
            topDoc.querySelector('main h1, article h1, h1')?.textContent,
            topDoc.title,
          ];
          rawTitle = candidates.find((c) => !isJunkTitle(c)) || "";
        }
      } catch (e) {
        // Cross-origin iframe (embedded CDN player) — fall through to cachedTabTitle!
      }
    }

    // 4. Current document explicit title / <h1> / document.title
    if (isJunkTitle(rawTitle)) {
      const localCandidates = [
        document.querySelector('.movie-title, .film-title, .video-title, .ep-name, .entry-title, h1.title, .vjs-title')?.textContent,
        document.querySelector('main h1, article h1, h1')?.textContent,
        document.title,
      ];
      rawTitle = localCandidates.find((c) => !isJunkTitle(c)) || "";
    }

    // 5. Background-supplied tab title (from Chrome tabs API — essential for cross-origin CDN iframes!)
    if (isJunkTitle(rawTitle) && !isJunkTitle(cachedTabTitle)) {
      rawTitle = cachedTabTitle;
    }

    // 6. Meta tags as LAST resort only (never prefer static og:title over live DOM / document.title)
    if (isJunkTitle(rawTitle)) {
      try {
        rawTitle =
          window.top.document.querySelector('meta[property="og:title"]')?.getAttribute("content") ||
          window.top.document.querySelector('meta[name="twitter:title"]')?.getAttribute("content") ||
          "";
      } catch (e) {}
      if (isJunkTitle(rawTitle)) {
        rawTitle =
          document.querySelector('meta[property="og:title"]')?.getAttribute("content") ||
          document.querySelector('meta[name="twitter:title"]')?.getAttribute("content") ||
          "";
      }
    }

    let title = (rawTitle || "").trim();
    // Collapse multiple whitespace characters (common in scraped DOM text)
    title = title.replace(/\s+/g, " ").trim();

    // Strip common site name prefixes (e.g. "SabayFlix - Movie Name")
    title = title.replace(/^SabayFlix\s*[-|–—:]\s*/i, "");
    title = title.replace(/^MediaForge\s*[-|–—:]\s*/i, "");

    // Strip common site suffixes
    const SITE_SUFFIXES = [
      /\s*[|–—-]\s*YouTube.*$/i,
      /\s*[|–—-]\s*TikTok.*$/i,
      /\s*[|–—-]\s*Facebook.*$/i,
      /\s*[|–—-]\s*Instagram.*$/i,
      /\s*\/\s*X$/i,
      /\s*on\s+X\s*$/i,
      /\s*[|–—-]\s*SabayFlix.*$/i,
      /\s*[|–—-]\s*Sabay.*$/i,
      /\s*[|–—-]\s*KissKH.*$/i,
      /\s*[|–—-]\s*DramaBox.*$/i,
      /\s*[|–—-]\s*FlickReels.*$/i,
      /\s*[|–—-]\s*ShortMax.*$/i,
      /\s*[|–—-]\s*Netflix.*$/i,
      /\s*[|–—-]\s*Watch on.*$/i,
      /\s*[|–—-]\s*Free Movies.*$/i,
      /\s*[|–—-]\s*Online.*$/i,
    ];
    for (const pat of SITE_SUFFIXES) {
      title = title.replace(pat, "").trim();
    }

    return (!isJunkTitle(title) ? title : "") || (!isJunkTitle(cachedTabTitle) ? cachedTabTitle : "") || "Video";
  }

  function normalizeResolutionTier(height) {
    if (height >= 2000) return 2160;
    if (height >= 1300) return 1440;
    if (height >= 900) return 1080;
    if (height >= 600) return 720;
    if (height >= 400) return 480;
    if (height >= 300) return 360;
    if (height >= 200) return 240;
    return 144;
  }

  let _cachedDomVideoId = null;
  let _cachedDomLadder = null;

  /**
   * Extract YouTube video ID supporting standard, shorts, embed, and live URLs
   */
  function getYouTubeVideoIdFromUrl(url) {
    try {
      const parsed = new URL(url || window.location.href);
      const host = parsed.hostname.toLowerCase();
      if (host.includes("youtube.com")) {
        const v = parsed.searchParams.get("v");
        if (v) return v;
        if (parsed.pathname.startsWith("/shorts/")) return parsed.pathname.split("/shorts/")[1]?.split("/")[0]?.split("?")[0] || null;
        if (parsed.pathname.startsWith("/embed/")) return parsed.pathname.split("/embed/")[1]?.split("/")[0]?.split("?")[0] || null;
        if (parsed.pathname.startsWith("/live/")) return parsed.pathname.split("/live/")[1]?.split("/")[0]?.split("?")[0] || null;
      } else if (host.includes("youtu.be")) {
        return parsed.pathname.slice(1).split("?")[0] || null;
      }
    } catch (e) {}
    return null;
  }

  // Note: page_sniffer.js is loaded directly in MAIN world on YouTube via manifest.json.
  // Non-YouTube HLS/DASH/MP4 streams are captured natively at zero page-JS cost via
  // background.js chrome.webRequest.onHeadersReceived.

  /**
   * Synchronously read in-page player store element populated by page_sniffer.js (0ms access)
   */
  function readInPagePlayerStore() {
    try {
      const storeEl = document.getElementById("__mediaforge_player_store__");
      if (!storeEl || !storeEl.textContent) return null;
      const data = JSON.parse(storeEl.textContent);
      if (data && data.streamingData) {
        return data;
      }
    } catch (e) {}
    return null;
  }

  /**
   * Process in-page player data received from page_sniffer.js
   */
  function handleInPagePlayerData(streamingData, videoDetails = {}, source = "sniffer") {
    if (!streamingData) return;

    const currentVideoId = getYouTubeVideoIdFromUrl(window.location.href);

    // Verify video ID if present
    if (currentVideoId && videoDetails?.videoId && videoDetails.videoId !== currentVideoId) {
      return;
    }

    const ladder = parseStreamingDataToLadder(streamingData, videoDetails);
    if (ladder && ladder.length > 0) {
      detectedFormats = ladder;
      if (videoDetails?.title) {
        cachedTabTitle = videoDetails.title;
      }
      if (currentVideoId) {
        _cachedDomVideoId = currentVideoId;
        _cachedDomLadder = ladder;
      }
      updateHeaderTitle();
      updatePanelContent();
    }
  }

  // Listen for single cross-world window.postMessage from page_sniffer.js (Chromium & Firefox)
  window.addEventListener("message", (event) => {
    if (event.source !== window || !event.data) return;
    if (event.data.type === "__MEDIAFORGE_PLAYER_DATA__") {
      handleInPagePlayerData(event.data.streamingData, event.data.videoDetails, event.data.source);
    }
  });

  /**
   * Balanced-brace JSON extractor that parses arbitrary JSON objects from scripts without regex limits
   */
  function extractJsonAfterPattern(text, pattern) {
    const idx = text.search(pattern);
    if (idx === -1) return null;
    const start = text.indexOf("{", idx);
    if (start === -1) return null;

    let depth = 0;
    let inString = false;
    let escape = false;

    for (let i = start; i < text.length; i++) {
      const ch = text[i];
      if (escape) {
        escape = false;
        continue;
      }
      if (ch === "\\") {
        escape = true;
        continue;
      }
      if (ch === '"') {
        inString = !inString;
        continue;
      }
      if (!inString) {
        if (ch === "{") depth++;
        else if (ch === "}") {
          depth--;
          if (depth === 0) {
            try {
              return JSON.parse(text.slice(start, i + 1));
            } catch (e) {
              return null;
            }
          }
        }
      }
    }
    return null;
  }

  /**
   * Parse YouTube raw streamingData (adaptiveFormats & formats) into full format ladder.
   * Matches IDM's 16-stream list (4K 2160p, 1440p, 1080p, 720p, 480p, 360p, 240p, 144p, Audio).
   */
  function parseStreamingDataToLadder(streamingData, videoDetails = {}) {
    if (!streamingData) return null;
    const adaptive = streamingData.adaptiveFormats || [];
    const progressive = streamingData.formats || [];
    if (adaptive.length === 0 && progressive.length === 0) return null;

    const durationSec =
      parseFloat(videoDetails?.lengthSeconds) ||
      parseFloat(videoDetails?.duration) ||
      getVideoDuration() ||
      0;

    const seenTiers = new Map(); // key -> item
    let audioCl = 0;

    // 1. Process adaptive video streams (separate video and audio)
    for (const f of adaptive) {
      const rawH = f.height;
      const fps = f.fps || 30;
      const mime = f.mimeType || "";
      const isVideo = mime.startsWith("video/");
      const isAudio = mime.startsWith("audio/");

      if (isAudio) {
        let cl = parseInt(f.contentLength, 10) || 0;
        if (cl <= 0) {
          const dur = (parseInt(f.approxDurationMs, 10) / 1000) || durationSec;
          const br = f.averageBitrate || f.bitrate || 128000;
          if (dur > 0 && br > 0) cl = Math.round((br * dur) / 8);
        }
        if (cl > audioCl) audioCl = cl;
        continue;
      }

      if (!rawH || !isVideo) continue;
      const tier = normalizeResolutionTier(rawH);
      const isWebm = mime.includes("webm") || mime.includes("vp9") || mime.includes("av01");
      const ext = isWebm ? "mkv" : "mp4";

      let cl = parseInt(f.contentLength, 10) || 0;
      if (cl <= 0) {
        const dur = (parseInt(f.approxDurationMs, 10) / 1000) || durationSec;
        const br = f.averageBitrate || f.bitrate || 0;
        if (dur > 0 && br > 0) cl = Math.round((br * dur) / 8);
      }

      // Group by tier, container, and fps bracket so both 60fps and 30fps tiers (and MKV/MP4) appear like IDM
      const fpsInt = Math.round(fps);
      const fpsKey = fpsInt > 30 ? `${fpsInt}` : "std";
      const key = `${tier}_${ext}_${fpsKey}`;
      const existing = seenTiers.get(key);
      if (!existing || cl > existing.contentLength) {
        seenTiers.set(key, {
          tier: tier,
          rawHeight: rawH,
          fps: fpsInt,
          ext: ext,
          itag: f.itag,
          contentLength: cl,
          qualityLabel: f.qualityLabel || `${tier}p`,
        });
      }
    }

    // 2. Process progressive formats (itag 18, 22)
    for (const f of progressive) {
      const rawH = f.height;
      if (!rawH) continue;
      const tier = normalizeResolutionTier(rawH);
      const ext = (f.mimeType || "").includes("webm") ? "webm" : "mp4";
      const key = `${tier}_${ext}_prog`;
      if (!seenTiers.has(key)) {
        let cl = parseInt(f.contentLength, 10) || 0;
        if (cl <= 0 && durationSec > 0 && f.bitrate) {
          cl = Math.round((f.bitrate * durationSec) / 8);
        }
        seenTiers.set(key, {
          tier: tier,
          rawHeight: rawH,
          fps: f.fps || 30,
          ext: ext,
          itag: f.itag,
          contentLength: cl,
          qualityLabel: f.qualityLabel || `${tier}p`,
        });
      }
    }

    // 3. Sort formats: highest resolution first (2160p 4K down to 144p)
    const sortedItems = Array.from(seenTiers.values()).sort((a, b) => {
      if (b.tier !== a.tier) return b.tier - a.tier;
      if (b.fps !== a.fps) return b.fps - a.fps;
      if (b.tier >= 1440) return a.ext === "mkv" ? -1 : 1;
      return a.ext === "mp4" ? -1 : 1;
    });

    const ladder = [];
    sortedItems.forEach((item, idx) => {
      const fpsStr = item.fps > 30 ? ` ${item.fps} fps` : "";
      const qualityTag = item.tier >= 2000 ? " 4K" : (item.tier >= 720 ? " HD" : "");
      const sizeStr = item.contentLength > 0 ? ` (~${(item.contentLength / 1048576).toFixed(1)} MB)` : "";
      ladder.push({
        index: idx + 1,
        quality: `${item.tier}`,
        height: item.tier,
        raw_height: item.rawHeight,
        fps: item.fps,
        ext: item.ext,
        label: `${item.ext.toUpperCase()} file, quality ${item.tier}p${qualityTag}${fpsStr}${sizeStr}`,
        format_id: `${item.itag}`,
        filesize: item.contentLength,
      });
    });

    // 4. Add Audio-only stream
    if (ladder.length > 0) {
      const audioSizeStr = audioCl > 0 ? ` (~${(audioCl / 1048576).toFixed(1)} MB)` : "";
      ladder.push({
        index: ladder.length + 1,
        quality: "audio",
        height: null,
        raw_height: null,
        fps: null,
        ext: "m4a",
        label: `Audio Only (MP3 / M4A highest quality)${audioSizeStr}`,
        format_id: "bestaudio",
        filesize: audioCl,
      });
    }

    return ladder;
  }

  /**
   * Fast-path: extract YouTube adaptive video formats directly from page DOM scripts or sniffer store.
   * Runs in 0ms without waiting for network requests.
   */
  function extractYouTubeFormatsFromDOM() {
    try {
      const hostname = window.location.hostname || "";
      if (!hostname.includes("youtube.com") && !hostname.includes("youtu.be")) return null;

      const currentVideoId = getYouTubeVideoIdFromUrl(window.location.href);
      // Skip scanning multi-megabyte inline scripts on YouTube Home / Search / Subscriptions pages
      if (!currentVideoId) {
        return null;
      }

      if (_cachedDomVideoId === currentVideoId && _cachedDomLadder) {
        return _cachedDomLadder;
      }

      // Check sniffer store element first (populated by page_sniffer.js)
      const storeData = readInPagePlayerStore();
      if (storeData && storeData.streamingData) {
        if (!currentVideoId || !storeData.videoDetails?.videoId || storeData.videoDetails.videoId === currentVideoId) {
          const ladder = parseStreamingDataToLadder(storeData.streamingData, storeData.videoDetails);
          if (ladder && ladder.length > 0) {
            if (currentVideoId) {
              _cachedDomVideoId = currentVideoId;
              _cachedDomLadder = ladder;
            }
            return ladder;
          }
        }
      }

      // Check document scripts using balanced-brace extractor
      for (const script of document.scripts) {
        if (script.src) continue;
        const text = script.textContent;
        if (!text || text.length < 50 || !text.includes("ytInitialPlayerResponse")) continue;

        const data = extractJsonAfterPattern(text, /ytInitialPlayerResponse\s*=/);
        if (data && data.streamingData) {
          if (currentVideoId && data.videoDetails?.videoId && data.videoDetails.videoId !== currentVideoId) {
            continue;
          }
          const ladder = parseStreamingDataToLadder(data.streamingData, data.videoDetails);
          if (ladder && ladder.length > 0) {
            if (currentVideoId) {
              _cachedDomVideoId = currentVideoId;
              _cachedDomLadder = ladder;
            }
            return ladder;
          }
        }
      }
    } catch (e) {}
    return null;
  }

  /**
   * Request format ladder from in-page sniffer (0ms) or on-demand from desktop bridge.
   *
   * PERFORMANCE: Never spawns background yt-dlp/node.exe while simply loading or scrolling pages!
   * - On YouTube watch/shorts pages: in-page sniffer provides all 10-16 formats in 0ms; returns immediately.
   * - On other platforms (TikTok, Facebook, Instagram, X, etc.): defers desktop yt-dlp probe until
   *   `allowBackendProbe` is true (user opens the floating pill dropdown) and no formats/streams exist yet.
   */
  function fetchFormatsForCurrentVideo(force = false, allowBackendProbe = false) {
    const host = (window.location.hostname || "").toLowerCase();
    const path = (window.location.pathname || "").toLowerCase();
    if (
      host.includes("accounts.youtube.com") ||
      host.includes("accounts.google.com") ||
      host.includes("doubleclick.net") ||
      path.includes("rotatecookiespage")
    ) {
      return;
    }

    const resolvedUrl = resolveVideoPermalink(activeVideoElement);
    const cleanUrl = cleanMediaUrl(resolvedUrl, false);
    if (!force && lastFetchedUrl === cleanUrl && detectedFormats.length > 0) {
      return;
    }

    const isYouTube = host.includes("youtube.com") || host.includes("youtu.be");
    if (isYouTube && !getYouTubeVideoIdFromUrl(cleanUrl)) {
      return;
    }

    lastFetchedUrl = cleanUrl;

    // 1. Fast path on YouTube: read in-page sniffer store / scripts (0ms, zero CPU/network hit)
    if (isYouTube) {
      const domFormats = extractYouTubeFormatsFromDOM();
      if (domFormats && domFormats.length > 0) {
        detectedFormats = domFormats;
        updatePanelContent();
        return; // In-page formats already complete — never spawn redundant backend yt-dlp!
      }
      // Ask page_sniffer.js once if store wasn't ready yet
      try {
        window.postMessage({ type: "__MEDIAFORGE_POLL_PLAYER__" }, "*");
      } catch (e) {}
    }

    // 2. Only probe desktop yt-dlp backend on-demand (when user opens the dropdown and formats are missing)
    if (!allowBackendProbe) {
      return;
    }
    if (detectedFormats.length > 0 && !force) {
      return;
    }

    // Only query backend yt-dlp if URL is on a known video platform or is a direct media file/stream
    const isSupportedDomain = KNOWN_YTDL_DOMAINS.some((d) => host.includes(d));
    const isDirectMedia = cleanUrl.includes(".m3u8") || cleanUrl.includes(".mpd") || /\.(mp4|ts|webm|mkv)(\?|$)/i.test(cleanUrl);

    if (!isSupportedDomain && !isDirectMedia) {
      return;
    }

    // 3. Query MediaForge local bridge for verified format ladder on-demand
    if (formatFetchInProgress && !force) return;
    formatFetchInProgress = true;

    safeSendMessage(
      {
        action: "GET_VIDEO_FORMATS",
        url: cleanUrl,
        page_url: window.location.href,
      },
      (response) => {
        formatFetchInProgress = false;
        if (response && response.success && Array.isArray(response.formats) && response.formats.length > 0) {
          // IMPORTANT: Never downgrade rich in-page format list (10-16 formats) to a smaller backend list!
          if (!detectedFormats || detectedFormats.length === 0 || response.formats.length >= detectedFormats.length) {
            detectedFormats = response.formats;
            updatePanelContent();
          }
        }
      }
    );
  }

  /**
   * Handle SPA client-side dynamic navigation (YouTube, TikTok, Instagram, SPAs)
   * Cleans up previous video streams and re-detects the new video's formats and title.
   */
  function handlePageNavigation(force = false) {
    const newUrl = window.location.href;
    if (!force && newUrl === currentTrackedUrl) {
      return;
    }

    currentTrackedUrl = newUrl;

    // 1. Reset detected streams and format state
    detectedStreams = [];
    detectedFormats = [];
    lastFetchedUrl = "";
    formatFetchInProgress = false;
    cachedTabTitle = "";
    lastRenderedKey = "";

    // 2. Tell background script to wipe previous tab media
    safeSendMessage({ action: "CLEAR_TAB_MEDIA" });

    // 3. Reset UI panel dropdown if open
    if (floatingRoot) {
      const panel = floatingRoot.querySelector(".mf-floating-panel");
      if (panel) {
        panel.classList.remove("open");
        isPanelOpen = false;
      }
      const badge = floatingRoot.querySelector("#mf-badge");
      if (badge) badge.textContent = "0";

      const list = floatingRoot.querySelector("#mf-streams-list");
      if (list) {
        list.innerHTML = `
          <div class="mf-stream-item mf-format-item">
            <div class="mf-stream-info">
              <span class="mf-stream-title">Detecting video streams…</span>
              <span class="mf-stream-meta">Waiting for video playback</span>
            </div>
          </div>
        `;
      }
    }

    _cachedDomVideoId = null;
    _cachedDomLadder = null;

    // 4. Update title with immediate & debounced sync
    updateHeaderTitle();
    setTimeout(() => {
      safeSendMessage({ action: "GET_TAB_TITLE" }, (res) => {
        if (res && res.title) {
          cachedTabTitle = res.title;
          updateHeaderTitle();
        }
      });
      scanForMediaElements();
      const allVideos = Array.from(document.querySelectorAll("video"));
      const bestVideo = allVideos.find((v) => !v.paused && v.currentTime > 0) || allVideos[0];
      if (bestVideo) {
        onMediaActivity(bestVideo, true);
      }
      fetchFormatsForCurrentVideo(true);
    }, 250);
  }

  /**
   * Initialize DOM observer and media event listeners
   */
  function init() {
    // Never run in authentication, tracking, or cookie rotation iframes
    const host = (window.location.hostname || "").toLowerCase();
    const path = (window.location.pathname || "").toLowerCase();
    if (
      host.includes("accounts.youtube.com") ||
      host.includes("accounts.google.com") ||
      path.includes("rotatecookiespage") ||
      host.includes("doubleclick.net") ||
      host.includes("googlesyndication.com")
    ) {
      return;
    }

    loadSavedPillPosition();
    scanForMediaElements();

    // === PERFORMANCE FIX v2: Replaced subtree MutationObserver with lightweight approach ===
    // Problem: Even with filtering, a subtree MutationObserver on TikTok/heavy SPAs fires
    // thousands of times/second. Iterating mutations + querySelector("video") on each added
    // node is itself expensive. Instead, we use a two-pronged strategy:
    //
    // 1. A SHALLOW observer on <body> (childList only, NO subtree) that catches top-level
    //    container additions (covers most video player injections).
    // 2. A slow periodic scan (every 3 seconds) as a safety net for deeply nested videos.
    //    This is cheap because querySelectorAll("video") is a single native call.

    let _shallowScanTimer = null;
    const shallowObserver = new MutationObserver(() => {
      // Coalesce rapid-fire mutations into a single delayed scan
      if (_shallowScanTimer) return;
      _shallowScanTimer = setTimeout(() => {
        _shallowScanTimer = null;
        scanForMediaElements();
      }, 600);
    });

    // Only watch direct children of body — NOT the entire subtree
    if (document.body) {
      shallowObserver.observe(document.body, { childList: true, subtree: false });
    }

    // Safety-net: periodic scan for videos that appear deep in the DOM (e.g. inside
    // dynamically loaded iframes or nested SPA containers). 3s is long enough to be
    // invisible to performance but short enough to catch videos within a few seconds.
    setInterval(() => {
      const videos = document.querySelectorAll("video");
      for (const v of videos) {
        if (!v.__mf_bound__) {
          scanForMediaElements();
          break;
        }
      }
    }, 3000);

    // Reposition on window scroll or resize — attached LAZILY only once a <video> or floating panel
    // exists on this page (zero scroll-capture overhead on text/non-media websites like Google/Gmail/Docs).
    let _rafPosition = null;
    let _scrollSyncTimer = null;
    let _scrollListenersAttached = false;
    function throttledPosition() {
      if (!_rafPosition) {
        _rafPosition = requestAnimationFrame(() => {
          _rafPosition = null;
          updatePanelPosition();
        });
      }
      if (!_scrollSyncTimer) {
        _scrollSyncTimer = setTimeout(() => {
          _scrollSyncTimer = null;
          syncActiveVideoOnScroll();
        }, 220);
      }
    }
    ensureScrollListenersAttached = function () {
      if (_scrollListenersAttached) return;
      _scrollListenersAttached = true;
      window.addEventListener("scroll", throttledPosition, { passive: true, capture: true });
      window.addEventListener("resize", throttledPosition, { passive: true });
    };
    document.addEventListener("fullscreenchange", handleFullscreenChange);

    const isTopFrame = window === window.top;

    // Hook History API for instant client-side SPA navigation (top frame only)
    if (isTopFrame) {
      try {
        const origPush = history.pushState;
        history.pushState = function (...args) {
          const ret = origPush.apply(this, args);
          window.dispatchEvent(new Event("mf-locationchange"));
          return ret;
        };
        const origReplace = history.replaceState;
        history.replaceState = function (...args) {
          const ret = origReplace.apply(this, args);
          window.dispatchEvent(new Event("mf-locationchange"));
          return ret;
        };
      } catch (e) {}

      window.addEventListener("popstate", () => window.dispatchEvent(new Event("mf-locationchange")));
      window.addEventListener("hashchange", () => window.dispatchEvent(new Event("mf-locationchange")));
      window.addEventListener("mf-locationchange", () => handlePageNavigation());

      // Listen for site-specific SPA events (no heavy subtree MutationObserver on YouTube metadata!)
      window.addEventListener("yt-navigate-finish", () => handlePageNavigation(true));
      window.addEventListener("yt-page-data-updated", () => {
        throttledTitleUpdate();
        throttledPanelUpdate();
        fetchFormatsForCurrentVideo(false, false);
      });

      // Fallback SPA URL check (top frame only)
      setInterval(() => {
        if (window.location.href !== currentTrackedUrl) {
          handlePageNavigation();
        }
      }, 2500);

      // Observe title tag for SPA dynamic page changes (throttled, top frame only)
      const titleEl = document.querySelector("title");
      if (titleEl) {
        new MutationObserver(() => {
          throttledTitleUpdate();
          throttledPanelUpdate();
        }).observe(titleEl, { childList: true, characterData: true, subtree: true });
      }
    }

    // Listen for background script notifications about detected network streams
    chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
      if (message.action === "GET_PAGE_VIDEOS") {
        scanForMediaElements();
        const videos = collectPageVideos();
        if (detectedFormats.length === 0) {
          const domFormats = extractYouTubeFormatsFromDOM();
          if (domFormats && domFormats.length > 0) {
            detectedFormats = domFormats;
          }
        }
        sendResponse({
          success: true,
          videos: videos,
          formats: detectedFormats,
          activeUrl: cleanMediaUrl(resolveVideoPermalink(activeVideoElement), false),
          activeTitle: getCleanTitle(activeVideoElement),
        });
        return true;
      }

      if (message.action === "PAGE_NAVIGATED") {
        handlePageNavigation(true);
        return;
      }

      if (message.action === "NEW_MEDIA_DETECTED" && message.media) {
        if (message.tabTitle) {
          cachedTabTitle = message.tabTitle;
        }
        addStreamToList(message.media, Boolean(message.replaceHls));
        showFloatingPanel(activeVideoElement);
        updatePanelContent();
        return;
      }

      if (message.action === "TOGGLE_FLOATING_PANEL") {
        if (!floatingRoot) {
          scanForMediaElements();
          showFloatingPanel(activeVideoElement);
        }
        if (floatingRoot) {
          const trigger = floatingRoot.querySelector("#mf-main-trigger");
          if (trigger) trigger.click();
        }
        return;
      }
    });

    // Only top frame queries already-detected tab media/title on startup (avoids N× iframe IPC spam)
    if (isTopFrame) {
      safeSendMessage({ action: "GET_TAB_MEDIA" }, (response) => {
        if (response) {
          if (response.tabTitle) {
            cachedTabTitle = response.tabTitle;
          }
          if (Array.isArray(response.media) && response.media.length > 0) {
            // Preserve newest-first ordering supplied by background.js
            [...response.media].reverse().forEach((m) => addStreamToList(m, false));
            showFloatingPanel(activeVideoElement);
          }
          updatePanelContent();
        }
      });
    }
  }

  /**
   * Scan page for <video> and <audio> elements
   */
  function scanForMediaElements() {
    const videos = document.querySelectorAll("video");
    if (videos.length > 0) {
      ensureScrollListenersAttached();
    }
    videos.forEach((video) => {
      if (video.__mf_bound__) return;
      video.__mf_bound__ = true;

      // When video plays, changes duration, or loads metadata, attach floating download panel
      // PERFORMANCE FIX: Use throttled updates instead of direct calls
      ["play", "playing", "loadedmetadata", "durationchange", "canplay"].forEach((evt) => {
        video.addEventListener(evt, () => {
          onMediaActivity(video);
          throttledPanelUpdate();
        }, { passive: true });
      });

      // Multi-video pages: hovering a video switches the floating pill to that video,
      // EXCEPT on dedicated single-video pages where the main video is actively playing
      // (prevents hovering a sidebar preview thumbnail from hijacking the main video).
      video.addEventListener(
        "mouseenter",
        () => {
          if (isPanelOpen || isDragging) return;
          if (
            isDedicatedPlatformVideoPage(window.location.href) &&
            activeVideoElement &&
            activeVideoElement.isConnected &&
            !activeVideoElement.paused
          ) {
            return;
          }
          const rect = video.getBoundingClientRect();
          if (rect.width >= 140 && rect.height >= 100 && activeVideoElement !== video) {
            onMediaActivity(video);
            throttledPanelUpdate();
          }
        },
        { passive: true }
      );

      // Track src changes on the video element (e.g. TikTok, Shorts, video players)
      // PERFORMANCE FIX: Store observer in WeakMap for cleanup when video is removed
      const srcObserver = new MutationObserver(() => {
        onMediaActivity(video, true);
        throttledPanelUpdate();
      });
      srcObserver.observe(video, { attributes: true, attributeFilter: ["src"] });
      _videoObservers.set(video, srcObserver);

      // If video already has a source or is playing, trigger immediately
      if (video.currentSrc || video.src || (!video.paused && video.currentTime > 0)) {
        onMediaActivity(video);
      }
    });

    // PERFORMANCE FIX: Clean up observers for videos that have been removed from the DOM
    // This prevents leaked MutationObservers from accumulating on scroll-heavy pages like TikTok
    if (activeVideoElement && !activeVideoElement.isConnected) {
      const obs = _videoObservers.get(activeVideoElement);
      if (obs) {
        obs.disconnect();
        _videoObservers.delete(activeVideoElement);
      }
      activeVideoElement = null;
    }
  }

  /**
   * Pick the most visible/playing <video> in the current viewport when scrolling a feed
   * (Facebook Reels/Feed, TikTok For You, YouTube Shorts, Instagram Reels, or multi-video pages).
   */
  function pickMostVisibleVideo() {
    const videos = Array.from(document.querySelectorAll("video"));
    if (videos.length === 0) return null;
    const vpH = window.innerHeight || document.documentElement.clientHeight || 800;
    const vpW = window.innerWidth || document.documentElement.clientWidth || 1200;
    const vpCenterY = vpH / 2;

    let bestPlaying = null;
    let bestPlayingDist = Infinity;
    let bestVisible = null;
    let bestVisibleDist = Infinity;

    for (const v of videos) {
      if (!v.isConnected) continue;
      const r = v.getBoundingClientRect();
      if (r.width < 120 || r.height < 90) continue;
      if (r.bottom < 60 || r.top > vpH - 60 || r.right < 40 || r.left > vpW - 40) continue;

      const centerY = r.top + r.height / 2;
      const dist = Math.abs(centerY - vpCenterY);
      if (!v.paused && v.readyState >= 2) {
        if (dist < bestPlayingDist) {
          bestPlayingDist = dist;
          bestPlaying = v;
        }
      }
      if (dist < bestVisibleDist) {
        bestVisibleDist = dist;
        bestVisible = v;
      }
    }
    return bestPlaying || bestVisible;
  }

  function syncActiveVideoOnScroll() {
    if (isPanelOpen || isDragging) return;
    scanForMediaElements();
    const candidate = pickMostVisibleVideo();
    if (!candidate) return;
    const newPermalink = resolveVideoPermalink(candidate);
    if (candidate !== activeVideoElement || (newPermalink && newPermalink !== currentVideoPermalink)) {
      onMediaActivity(candidate, newPermalink !== currentVideoPermalink);
      throttledTitleUpdate();
    }
    // Always re-check panel content on scroll so newly visible videos update "Videos on This Page"
    // (updatePanelContent() is a fast no-op when currentKey matches lastRenderedKey)
    throttledPanelUpdate();
  }

  /**
   * Handle video activity and register its source
   */
  function onMediaActivity(video, isSrcChange = false) {
    if (!video || !video.isConnected) return;

    const currentSrc = video.currentSrc || video.src || "";
    const resolvedPermalink = resolveVideoPermalink(video);
    const permalinkChanged = Boolean(
      resolvedPermalink && currentVideoPermalink && resolvedPermalink !== currentVideoPermalink
    );
    const srcChanged = Boolean(currentSrc && lastActiveVideoSrc && currentSrc !== lastActiveVideoSrc);
    const elementChanged = activeVideoElement !== null && activeVideoElement !== video;
    const isNewVideo = elementChanged || srcChanged || permalinkChanged;

    activeVideoElement = video;
    if (currentSrc) {
      lastActiveVideoSrc = currentSrc;
    }
    if (resolvedPermalink) {
      currentVideoPermalink = resolvedPermalink;
    }

    if (isNewVideo) {
      // Clear stale quality formats from the previously active feed/post video immediately
      detectedFormats = [];
      lastFetchedUrl = "";
      lastRenderedKey = "";

      if (permalinkChanged) {
        detectedStreams = [];
      } else if (srcChanged || isSrcChange) {
        // Prune older episode/video streams while keeping any fresh manifest captured within
        // the last 2.5s (avoids racing HLS.js loadSource() -> blob: attachMedia() on episode switches)
        const freshCutoff = Date.now() - 2500;
        detectedStreams = detectedStreams.filter(
          (s) => typeof s.timestamp === "number" && s.timestamp >= freshCutoff
        );
      }
    }

    if (currentSrc && !currentSrc.startsWith("blob:") && !currentSrc.startsWith("data:")) {
      const isM3U8 = currentSrc.includes(".m3u8");
      const mediaItem = {
        url: currentSrc,
        type: isM3U8 ? "hls" : "video",
        format: isM3U8 ? "HLS Master Stream (.m3u8)" : "Direct HTML5 Video",
        timestamp: Date.now(),
      };
      addStreamToList(mediaItem, isM3U8);
      safeSendMessage({ action: "REGISTER_PAGE_VIDEO", media: mediaItem });
    }

    fetchFormatsForCurrentVideo(isNewVideo);
    showFloatingPanel(video);
  }

  /**
   * Add a stream to the local stream registry (newest-first so index 0 is always the active episode/video)
   */
  function addStreamToList(media, replaceHls = false) {
    if (!media || !media.url) return;
    const isHls = media.type === "hls" || media.url.includes(".m3u8");
    if (isHls && replaceHls) {
      detectedStreams = detectedStreams.filter(
        (s) => s.type !== "hls" && !(s.url && s.url.includes(".m3u8"))
      );
    }
    const existingIdx = detectedStreams.findIndex((s) => s.url === media.url);
    if (existingIdx === -1) {
      detectedStreams.unshift(media);
      if (detectedStreams.length > 30) {
        detectedStreams.length = 30;
      }
      lastRenderedKey = "";
      updatePanelContent();
    } else if (isHls && replaceHls && existingIdx > 0) {
      const [item] = detectedStreams.splice(existingIdx, 1);
      detectedStreams.unshift(item);
      lastRenderedKey = "";
      updatePanelContent();
    }
  }

  /**
   * Create or display the floating download panel near the video or iframe
   */
  function showFloatingPanel(video) {
    if (video) {
      activeVideoElement = video;
    }
    // If inside an iframe and not in fullscreen mode, let the top window show the panel above our iframe
    if (window !== window.top && !document.fullscreenElement) {
      return;
    }

    if (!floatingRoot) {
      createFloatingPanel();
    }
    ensureScrollListenersAttached();

    // Attach to correct parent (handle fullscreen mode)
    const targetParent = document.fullscreenElement || document.body;
    if (floatingRoot.parentElement !== targetParent) {
      targetParent.appendChild(floatingRoot);
    }

    updatePanelPosition();
    floatingRoot.style.display = "block";
  }

  // SVG Film / Video icon for the title row
  const FILM_ICON_SVG = `<svg class="mf-video-title-icon" viewBox="0 0 24 24"><path d="M18 4l2 3h-3l-2-3h-2l2 3h-3l-2-3H8l2 3H7L5 4H4c-1.1 0-2 .9-2 2v12c0 1.1.9 2 2 2h16c1.1 0 2-.9 2-2V4h-4z"/></svg>`;
  const CHEVRON_DOWN_SVG = `<svg class="mf-pill-arrow" viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 4.5L6 8L9.5 4.5"/></svg>`;
  const DRAG_GRIP_SVG = `<span class="mf-drag-grip" title="Drag to reposition (Double-click to reset)"><svg viewBox="0 0 6 10" width="6" height="10" fill="currentColor"><circle cx="1.5" cy="2" r="1"/><circle cx="4.5" cy="2" r="1"/><circle cx="1.5" cy="5" r="1"/><circle cx="4.5" cy="5" r="1"/><circle cx="1.5" cy="8" r="1"/><circle cx="4.5" cy="8" r="1"/></svg></span>`;

  /**
   * Construct the floating panel DOM (new two-row header: brand + video title)
   */
  function createFloatingPanel() {
    floatingRoot = document.createElement("div");
    floatingRoot.id = "mediaforge-floating-root";

    floatingRoot.innerHTML = `
      <div class="mf-floating-panel">
        <button class="mf-pill-btn" id="mf-main-trigger" title="Download with MediaForge (Drag to move • Double-click to reset)">
          ${DRAG_GRIP_SVG}
          <img class="mf-pill-icon" src="${APP_ICON_URL}" alt="MediaForge" />
          <span class="mf-pill-text" id="mf-pill-text">Download this video</span>
          <span class="mf-pill-badge" id="mf-badge">0</span>
          ${CHEVRON_DOWN_SVG}
        </button>

        <div class="mf-dropdown" id="mf-dropdown">
          <div class="mf-dropdown-header">
            <!-- Row 1: App brand + controls -->
            <div class="mf-dropdown-app-row">
              <div class="mf-app-brand">
                <img class="mf-app-icon" src="${APP_ICON_URL}" alt="MediaForge" />
                <span class="mf-app-name">MediaForge</span>
                <span class="mf-dropdown-count" id="mf-dropdown-count">0 Available</span>
              </div>
              <div class="mf-header-controls">
                <button class="mf-dropdown-help" id="mf-help-btn" title="About MediaForge">?</button>
                <button class="mf-dropdown-close" id="mf-close-btn" title="Close">×</button>
              </div>
            </div>
            <!-- Row 2: Actual video title (like IDM) -->
            <div class="mf-video-title-row">
              ${FILM_ICON_SVG}
              <span class="mf-dropdown-title" id="mf-dropdown-title">Detecting title…</span>
            </div>
          </div>

          <div class="mf-streams-list" id="mf-streams-list">
            <!-- Streams populated dynamically matching IDM quality ladder -->
          </div>
        </div>

        <div class="mf-toast" id="mf-toast">✓ Sent to MediaForge!</div>
      </div>
    `;

    // Wire events
    const trigger = floatingRoot.querySelector("#mf-main-trigger");
    const panel = floatingRoot.querySelector(".mf-floating-panel");
    const closeBtn = floatingRoot.querySelector("#mf-close-btn");
    const helpBtn = floatingRoot.querySelector("#mf-help-btn");

    // === IDM-STYLE DRAGGABLE POSITIONING HANDLERS ===
    let startX = 0;
    let startY = 0;
    let startLeft = 0;
    let startTop = 0;
    let containerWidth = 0;
    let containerHeight = 0;
    let pillWidth = 0;
    let pillHeight = 0;

    function onPointerMove(e) {
      const dx = e.clientX - startX;
      const dy = e.clientY - startY;

      if (!dragHasMoved && (Math.abs(dx) > 4 || Math.abs(dy) > 4)) {
        dragHasMoved = true;
        isDragging = true;
        floatingRoot.classList.add("mf-is-dragging");
        // Close dropdown if open while dragging
        if (isPanelOpen) {
          isPanelOpen = false;
          panel.classList.remove("open");
        }
      }

      if (dragHasMoved) {
        let newLeft = startLeft + dx;
        let newTop = startTop + dy;

        const maxLeft = Math.max(6, containerWidth - pillWidth - 6);
        const maxTop = Math.max(6, containerHeight - pillHeight - 6);
        newLeft = Math.max(6, Math.min(maxLeft, newLeft));
        newTop = Math.max(6, Math.min(maxTop, newTop));

        floatingRoot.style.left = `${newLeft}px`;
        floatingRoot.style.top = `${newTop}px`;
        floatingRoot.style.right = "auto";
        floatingRoot.style.bottom = "auto";

        // Dynamically adjust dropdown alignment while moving
        const isLeft = (newLeft + pillWidth / 2) < (containerWidth / 2);
        const isBottom = (newTop + pillHeight / 2) > (containerHeight / 2);
        panel.classList.toggle("align-left", isLeft);
        panel.classList.toggle("open-up", isBottom);
      }
    }

    function onPointerUp(e) {
      window.removeEventListener("pointermove", onPointerMove, true);
      window.removeEventListener("pointerup", onPointerUp, true);
      window.removeEventListener("pointercancel", onPointerUp, true);

      if (dragHasMoved) {
        isDragging = false;
        floatingRoot.classList.remove("mf-is-dragging");

        const rect = floatingRoot.getBoundingClientRect();
        let currentLeft = 0;
        let currentTop = 0;

        if (floatingRoot.parentElement && floatingRoot.style.position === "absolute") {
          const parentRect = floatingRoot.parentElement.getBoundingClientRect();
          currentLeft = rect.left - parentRect.left;
          currentTop = rect.top - parentRect.top;
        } else {
          currentLeft = rect.left;
          currentTop = rect.top;
        }

        const isLeft = (currentLeft + pillWidth / 2) < (containerWidth / 2);
        const isBottom = (currentTop + pillHeight / 2) > (containerHeight / 2);

        const corner = `${isBottom ? "bottom" : "top"}-${isLeft ? "left" : "right"}`;
        const offsetX = isLeft
          ? Math.max(6, Math.round(currentLeft))
          : Math.max(6, Math.round(containerWidth - (currentLeft + pillWidth)));
        const offsetY = isBottom
          ? Math.max(6, Math.round(containerHeight - (currentTop + pillHeight)))
          : Math.max(6, Math.round(currentTop));

        savePillPosition({ corner, offsetX, offsetY });

        suppressClick = true;
        setTimeout(() => {
          suppressClick = false;
        }, 160);
      }
    }

    trigger.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return; // Only primary mouse/touch button
      if (e.target.closest(".mf-dropdown-help, .mf-dropdown-close, .mf-dropdown")) return;

      dragHasMoved = false;
      startX = e.clientX;
      startY = e.clientY;

      pillWidth = floatingRoot.offsetWidth || 180;
      pillHeight = floatingRoot.offsetHeight || 34;

      if (floatingRoot.parentElement && floatingRoot.style.position === "absolute") {
        const parentRect = floatingRoot.parentElement.getBoundingClientRect();
        containerWidth = floatingRoot.parentElement.clientWidth;
        containerHeight = floatingRoot.parentElement.clientHeight;
        const rootRect = floatingRoot.getBoundingClientRect();
        startLeft = rootRect.left - parentRect.left;
        startTop = rootRect.top - parentRect.top;
      } else {
        containerWidth = window.innerWidth;
        containerHeight = window.innerHeight;
        const rootRect = floatingRoot.getBoundingClientRect();
        startLeft = rootRect.left;
        startTop = rootRect.top;
      }

      window.addEventListener("pointermove", onPointerMove, true);
      window.addEventListener("pointerup", onPointerUp, true);
      window.addEventListener("pointercancel", onPointerUp, true);
    });

    trigger.addEventListener("click", (e) => {
      if (suppressClick) {
        e.stopPropagation();
        e.preventDefault();
        return;
      }
      e.stopPropagation();
      isPanelOpen = !isPanelOpen;
      panel.classList.toggle("open", isPanelOpen);
      if (isPanelOpen) {
        if (!cachedTabTitle) {
          safeSendMessage({ action: "GET_TAB_TITLE" }, (res) => {
            if (res && res.title) {
              cachedTabTitle = res.title;
              updateHeaderTitle();
              updatePanelContent();
            }
          });
        }
        updateHeaderTitle();
        if (detectedFormats.length === 0) {
          fetchFormatsForCurrentVideo(true, true);
        }
      }
    });

    // Double-click to reset pill position back to default corner
    trigger.addEventListener("dblclick", (e) => {
      e.stopPropagation();
      e.preventDefault();
      userPillPos = { corner: "top-right", offsetX: 12, offsetY: 12 };
      savePillPosition(userPillPos);
      updatePanelPosition();
      showToast("Position reset to default");
    });

    closeBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      isPanelOpen = false;
      panel.classList.remove("open");
    });

    if (helpBtn) {
      helpBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        showToast("MediaForge Downloader — Ultra-fast media downloader");
      });
    }

    // Close on click outside
    document.addEventListener("click", (e) => {
      if (isPanelOpen && !floatingRoot.contains(e.target)) {
        isPanelOpen = false;
        panel.classList.remove("open");
      }
    });

    document.body.appendChild(floatingRoot);
    updateHeaderTitle();
  }

  /**
   * Find best element on page to anchor the floating download button above:
   * 1. Active <video> element
   * 2. Any visible <video> element
   * 3. An <iframe> that hosts a video player (crucial for javhd.today, sextb.net, embed players)
   * 4. A container with class/id matching player
   * 5. Returns null if no suitable visual anchor is found
   */
  function findBestPlayerElement() {
    // 1. Current active video element if still connected and visible
    if (activeVideoElement && activeVideoElement.isConnected) {
      const r = activeVideoElement.getBoundingClientRect();
      if (r.width >= 40 && r.height >= 40) {
        return activeVideoElement;
      }
    }

    // 2. Visible <video> elements on page
    const allVideos = Array.from(document.querySelectorAll("video"));
    for (const v of allVideos) {
      if (!v.isConnected) continue;
      const r = v.getBoundingClientRect();
      if (r.width >= 120 && r.height >= 80) {
        activeVideoElement = v;
        return v;
      }
    }

    // 3. <iframe> elements (e.g. javhd.today, sextb.net, embed players)
    const iframes = Array.from(document.querySelectorAll("iframe"));
    if (iframes.length > 0) {
      // 3a: iframes with player/embed/stream/video/turbo/cloud/jwplayer in id, class, or src
      for (const f of iframes) {
        if (!f.isConnected) continue;
        const hints = `${f.id} ${f.className} ${f.src} ${f.name} ${f.getAttribute("title") || ""}`.toLowerCase();
        if (
          hints.includes("player") ||
          hints.includes("embed") ||
          hints.includes("stream") ||
          hints.includes("video") ||
          hints.includes("watch") ||
          hints.includes("turbo") ||
          hints.includes("cloud") ||
          hints.includes("hls") ||
          hints.includes("jwplayer")
        ) {
          const r = f.getBoundingClientRect();
          if (r.width >= 160 && r.height >= 100) {
            return f;
          }
        }
      }

      // 3b: Largest visible iframe on the page with video player proportions (excluding obvious ad iframes)
      let largestIframe = null;
      let maxArea = 0;
      for (const f of iframes) {
        if (!f.isConnected) continue;
        const src = (f.src || "").toLowerCase();
        if (
          src.includes("doubleclick") ||
          src.includes("googlead") ||
          src.includes("googlesyndication") ||
          src.includes("banner") ||
          src.includes("spot")
        ) {
          continue;
        }
        const r = f.getBoundingClientRect();
        const area = r.width * r.height;
        if (r.width >= 200 && r.height >= 120 && area > maxArea) {
          maxArea = area;
          largestIframe = f;
        }
      }
      if (largestIframe) return largestIframe;
    }

    // 4. Common player container selectors
    const containers = Array.from(
      document.querySelectorAll(
        "#player, .player, #main-player, .main-player, #player-container, .player-container, #video-player, .video-player, .vjs-tech, [data-player], .jwplayer"
      )
    );
    for (const c of containers) {
      if (!c.isConnected) continue;
      const r = c.getBoundingClientRect();
      if (r.width >= 200 && r.height >= 120) {
        return c;
      }
    }

    return null;
  }

  /**
   * Update position of the floating panel above video player or iframe
   */
  function updatePanelPosition() {
    if (!floatingRoot || isDragging) return;

    const panel = floatingRoot.querySelector(".mf-floating-panel");
    const anchor = findBestPlayerElement();
    const pos = userPillPos || { corner: "top-right", offsetX: 12, offsetY: 12 };
    const isLeft = pos.corner.includes("left");
    const isBottom = pos.corner.includes("bottom");

    if (panel) {
      panel.classList.toggle("align-left", isLeft);
      panel.classList.toggle("open-up", isBottom);
    }

    if (anchor) {
      const rect = anchor.getBoundingClientRect();
      const isFullscreen = !!document.fullscreenElement;

      // If the anchor is visible in viewport
      if (rect.width > 0 && rect.height > 0 && rect.bottom > 80 && rect.top < window.innerHeight - 80) {
        floatingRoot.style.display = "block";

        // Try to attach directly to player container for 120 FPS compositor-smooth scrolling
        const playerWrapper = anchor.closest("#movie_player, .html5-video-player, ytd-player, .player-container, #player") ||
          (anchor.parentElement && anchor.parentElement.clientWidth >= 200 ? anchor.parentElement : null);

        if (playerWrapper && !isFullscreen) {
          if (floatingRoot.parentElement !== playerWrapper) {
            const style = window.getComputedStyle(playerWrapper);
            if (style.position === "static") {
              playerWrapper.style.position = "relative";
            }
            playerWrapper.appendChild(floatingRoot);
          }
          floatingRoot.style.position = "absolute";

          const pWidth = playerWrapper.clientWidth;
          const pHeight = playerWrapper.clientHeight;
          const pillW = floatingRoot.offsetWidth || 180;
          const pillH = floatingRoot.offsetHeight || 34;

          floatingRoot.style.left = isLeft ? `${Math.min(pos.offsetX, Math.max(6, pWidth - pillW - 6))}px` : "auto";
          floatingRoot.style.right = !isLeft ? `${Math.min(pos.offsetX, Math.max(6, pWidth - pillW - 6))}px` : "auto";
          floatingRoot.style.top = !isBottom ? `${Math.min(pos.offsetY, Math.max(6, pHeight - pillH - 6))}px` : "auto";
          floatingRoot.style.bottom = isBottom ? `${Math.min(pos.offsetY, Math.max(6, pHeight - pillH - 6))}px` : "auto";
          floatingRoot.style.zIndex = "2147483647";
          return;
        }

        // Fallback for detached/iframe anchors: position: fixed relative to viewport or fullscreen element
        const targetParent = isFullscreen ? document.fullscreenElement : document.body;
        if (floatingRoot.parentElement !== targetParent) {
          targetParent.appendChild(floatingRoot);
        }
        floatingRoot.style.position = "fixed";

        if (isFullscreen) {
          const fsWidth = targetParent.clientWidth || window.innerWidth;
          const fsHeight = targetParent.clientHeight || window.innerHeight;
          const pillW = floatingRoot.offsetWidth || 180;
          const pillH = floatingRoot.offsetHeight || 34;

          floatingRoot.style.left = isLeft ? `${Math.min(pos.offsetX, Math.max(6, fsWidth - pillW - 6))}px` : "auto";
          floatingRoot.style.right = !isLeft ? `${Math.min(pos.offsetX, Math.max(6, fsWidth - pillW - 6))}px` : "auto";
          floatingRoot.style.top = !isBottom ? `${Math.min(pos.offsetY, Math.max(6, fsHeight - pillH - 6))}px` : "auto";
          floatingRoot.style.bottom = isBottom ? `${Math.min(pos.offsetY, Math.max(6, fsHeight - pillH - 6))}px` : "auto";
          floatingRoot.style.zIndex = "2147483647";
          return;
        }

        // Fixed relative to player's visible bounding rect
        const pillW = floatingRoot.offsetWidth || 180;
        const pillH = floatingRoot.offsetHeight || 34;

        if (isLeft) {
          floatingRoot.style.left = `${Math.max(12, rect.left + pos.offsetX)}px`;
          floatingRoot.style.right = "auto";
        } else {
          floatingRoot.style.right = `${Math.max(12, window.innerWidth - rect.right + pos.offsetX)}px`;
          floatingRoot.style.left = "auto";
        }

        if (isBottom) {
          floatingRoot.style.bottom = `${Math.max(12, window.innerHeight - rect.bottom + pos.offsetY)}px`;
          floatingRoot.style.top = "auto";
        } else {
          floatingRoot.style.top = `${Math.max(12, rect.top + pos.offsetY)}px`;
          floatingRoot.style.bottom = "auto";
        }

        floatingRoot.style.zIndex = "2147483647";
        return;
      }
    }

    // Fallback: If media streams are detected for this tab, NEVER hide the download button!
    // Dock it at the viewport edge according to user's saved corner preference
    if (detectedStreams.length > 0 || detectedFormats.length > 0) {
      if (floatingRoot.parentElement !== document.body) {
        document.body.appendChild(floatingRoot);
      }
      floatingRoot.style.display = "block";
      floatingRoot.style.position = "fixed";

      const vpW = window.innerWidth;
      const vpH = window.innerHeight;
      const pillW = floatingRoot.offsetWidth || 180;
      const pillH = floatingRoot.offsetHeight || 34;

      const useOffsetX = pos.offsetX || 24;
      const useOffsetY = pos.offsetY || 68;

      floatingRoot.style.left = isLeft ? `${Math.min(useOffsetX, Math.max(12, vpW - pillW - 12))}px` : "auto";
      floatingRoot.style.right = !isLeft ? `${Math.min(useOffsetX, Math.max(12, vpW - pillW - 12))}px` : "auto";
      floatingRoot.style.top = !isBottom ? `${Math.min(useOffsetY, Math.max(12, vpH - pillH - 12))}px` : "auto";
      floatingRoot.style.bottom = isBottom ? `${Math.min(useOffsetY, Math.max(12, vpH - pillH - 12))}px` : "auto";
      floatingRoot.style.zIndex = "2147483647";
    } else {
      floatingRoot.style.display = "none";
    }
  }

  /**
   * Update the badge and stream items inside dropdown
   * Lists available resolutions matching IDM (1080p 60fps, 720p 60fps, 480p, 360p, 240p, 144p)
   * or HLS direct options (TS file, MP4 file with duration).
   */
  /**
   * Update pill text and dropdown title header with actual video title (IDM-style)
   */
  function updateHeaderTitle() {
    if (!floatingRoot) return;
    const title = getCleanTitle();
    const pillEl = floatingRoot.querySelector("#mf-pill-text");
    const titleEl = floatingRoot.querySelector("#mf-dropdown-title");
    const trigger = floatingRoot.querySelector("#mf-main-trigger");
    const short = title.length > 26 ? title.slice(0, 24) + "…" : title;
    if (pillEl) pillEl.textContent = (short && short !== "Video") ? short : "Download this video";
    if (titleEl) titleEl.textContent = (title && title !== "Video") ? title : "Download this video";
    if (trigger && title && title !== "Video") {
      trigger.title = `Download with MediaForge: ${title}`;
    }
  }

  function updatePanelContent() {
    if (!floatingRoot) return;

    const badge = floatingRoot.querySelector("#mf-badge");
    const list = floatingRoot.querySelector("#mf-streams-list");
    if (!badge || !list) return;

    // Always keep header title in sync
    updateHeaderTitle();

    const cleanTitle = getCleanTitle();
    const shortTitle = cleanTitle.length > 36 ? cleanTitle.slice(0, 34) + "…" : cleanTitle;
    const duration = getVideoDuration();
    const durationStr = formatDuration(duration);

    // Guard against unnecessary DOM re-renders which cause hover flickering/blinking,
    // while still refreshing when newly scrolled-in page videos appear.
    const formatsKey = detectedFormats.map((f) => `${f.quality}_${f.label}`).join("|");
    const streamsKey = detectedStreams.map((s) => s.url).join("|");
    const pageVideos = collectPageVideos();
    const pageVideosKey = pageVideos
      .map((pv) => `${pv.url}_${pv.isActive ? 1 : 0}_${Math.round(pv.duration || 0)}`)
      .join("|");
    const currentKey = `${cleanTitle}_${formatsKey}_${streamsKey}_${pageVideosKey}`;
    if (lastRenderedKey === currentKey && list.children.length > 0) {
      return;
    }
    lastRenderedKey = currentKey;

    // 1. IF WE HAVE FORMAT LADDER (e.g. YouTube adaptive formats)
    if (detectedFormats.length > 0) {
      const videoFormats = [];
      const audioFormats = [];
      detectedFormats.forEach((f, idx) => {
        if (f.quality === "audio") {
          audioFormats.push({ ...f, originalIndex: idx });
        } else {
          videoFormats.push({ ...f, originalIndex: idx });
        }
      });

      const videoCount = videoFormats.length;
      badge.textContent = (videoCount > 0 ? videoCount : detectedFormats.length).toString();
      const countEl = floatingRoot.querySelector("#mf-dropdown-count");
      if (countEl) {
        countEl.textContent = `${detectedFormats.length} Available`;
      }

      const videoItemsHtml = videoFormats
        .map((f, vIdx) => {
          const qb = getQualityBadge(f.label, f.quality);
          return `
            <div class="mf-stream-item mf-format-item" data-index="${f.originalIndex}" title="${escapeHtml(cleanTitle)} - ${escapeHtml(f.label)}">
              <div class="mf-quality-badge-wrap">
                <span class="mf-quality-badge ${qb.cls}">${qb.text}</span>
              </div>
              <div class="mf-stream-info">
                <span class="mf-stream-title">${vIdx + 1}. ${escapeHtml(shortTitle)}</span>
                <span class="mf-stream-meta">${escapeHtml(f.label)}</span>
              </div>
              <button class="mf-stream-action mf-action-subtle" type="button" title="Download ${escapeHtml(f.label)}">
                ${DL_ICON_SVG}
                <span>Download</span>
              </button>
            </div>
          `;
        })
        .join("");

      const audioItemsHtml = audioFormats
        .map((f) => {
          const qb = getQualityBadge(f.label, f.quality);
          return `
            <div class="mf-stream-item mf-format-item mf-format-audio" data-index="${f.originalIndex}" title="${escapeHtml(cleanTitle)} - ${escapeHtml(f.label)}">
              <div class="mf-quality-badge-wrap">
                <span class="mf-quality-badge ${qb.cls}">${qb.text}</span>
              </div>
              <div class="mf-stream-info">
                <span class="mf-stream-title">Audio Track · ${escapeHtml(f.label)}</span>
                <span class="mf-stream-meta">Audio only stream (${f.ext || "m4a"})</span>
              </div>
              <button class="mf-stream-action mf-action-audio" type="button" title="Download audio (${escapeHtml(f.label)})">
                ${DL_ICON_SVG}
                <span>Audio</span>
              </button>
            </div>
          `;
        })
        .join("");

      const hasPlaylist =
        window.location.search.includes("list=") && !window.location.search.includes("list=RD");
      const playlistHtml = hasPlaylist
        ? `
          <div class="mf-stream-item mf-format-playlist" id="mf-download-playlist-item">
            <div class="mf-quality-badge-wrap">
              <span class="mf-quality-badge mf-badge-list">LIST</span>
            </div>
            <div class="mf-stream-info">
              <span class="mf-stream-title">Download Entire Playlist</span>
              <span class="mf-stream-meta">Queue all playlist videos in MediaForge</span>
            </div>
            <button class="mf-stream-action mf-action-playlist" type="button" title="Download Entire Playlist">
              ${DL_ICON_SVG}
              <span>Playlist</span>
            </button>
          </div>
        `
        : "";

      list.innerHTML = `
        <div class="mf-stream-item mf-format-all" id="mf-download-all-item">
          <div class="mf-quality-badge-wrap">
            <span class="mf-quality-badge mf-badge-best">BEST</span>
          </div>
          <div class="mf-stream-info">
            <span class="mf-stream-title">Download Highest Quality</span>
            <span class="mf-stream-meta">Fast multi-connection download (${videoFormats[0]?.height || detectedFormats[0]?.height || "1080"}p)</span>
          </div>
          <button class="mf-stream-action mf-action-primary" type="button" title="Download Highest Quality">
            ${DL_ICON_SVG}
            <span>Download</span>
          </button>
        </div>
        ${playlistHtml}
        ${videoItemsHtml ? `<div class="mf-section-header"><span>Video Streams</span></div>${videoItemsHtml}` : ""}
        ${audioItemsHtml ? `<div class="mf-section-header"><span>Audio Only</span></div>${audioItemsHtml}` : ""}
      `;

      // Wire download all item
      const downloadAllItem = list.querySelector("#mf-download-all-item");
      if (downloadAllItem) {
        const btn = downloadAllItem.querySelector(".mf-stream-action");
        if (btn) {
          btn.addEventListener("click", (e) => {
            e.stopPropagation();
            sendBestStreamToApp(true, false);
          });
        }
      }

      // Wire playlist item if present
      const playlistItem = list.querySelector("#mf-download-playlist-item");
      if (playlistItem) {
        const btn = playlistItem.querySelector(".mf-stream-action");
        if (btn) {
          btn.addEventListener("click", (e) => {
            e.stopPropagation();
            sendBestStreamToApp(true, true);
          });
        }
      }

      // Wire each quality item
      list.querySelectorAll(".mf-format-item").forEach((item) => {
        const btn = item.querySelector(".mf-stream-action");
        if (btn) {
          btn.addEventListener("click", (e) => {
            e.stopPropagation();
            const idx = parseInt(item.getAttribute("data-index"), 10);
            const f = detectedFormats[idx];
            if (f) {
              sendStreamPayload(
                cleanMediaUrl(resolveVideoPermalink(activeVideoElement), false),
                true,
                false,
                f.quality,
                f.label,
                f.ext || "best",
                f.format_id || null,
                "",
                f.filesize || 0
              );
            }
          });
        }
      });
      appendMultiVideoSection(list, pageVideos);
      return;
    }

    // On known yt-dlp platforms (YouTube, Facebook, TikTok, Instagram, X, Vimeo, Twitch, Reddit,
    // Bilibili, Dailymotion), never let raw preloaded/ad network streams hijack the active video
    // when we have a dedicated video page or resolved post permalink — fall through to AUTO/formats.
    const panelHost = (window.location.hostname || "").toLowerCase();
    const isSupportedPlatformPage = KNOWN_YTDL_DOMAINS.some((d) => panelHost.includes(d));
    const panelResolvedPermalink = resolveVideoPermalink(activeVideoElement);
    const preferPlatformPermalink =
      isSupportedPlatformPage &&
      (isDedicatedPlatformVideoPage(window.location.href) ||
        (panelResolvedPermalink && panelResolvedPermalink !== window.location.href));

    // 2. CHECK FOR HLS STREAM (Matches IDM SabayFlix screenshot 100%!)
    const hlsStream = !preferPlatformPermalink
      ? detectedStreams.find((s) => s.type === "hls" || (s.url && s.url.includes(".m3u8")))
      : null;

    if (hlsStream) {
      badge.textContent = "2";
      const countEl = floatingRoot.querySelector("#mf-dropdown-count");
      if (countEl) countEl.textContent = "2 Streams";

      const tsLabel = `TS file${durationStr ? `, ${durationStr}` : ""}`;
      const mp4Label = `MP4 file${durationStr ? `, ${durationStr}` : ""}`;

      list.innerHTML = `
        <div class="mf-stream-item mf-format-all" id="mf-download-all-item">
          <div class="mf-quality-badge-wrap">
            <span class="mf-quality-badge mf-badge-best">BEST</span>
          </div>
          <div class="mf-stream-info">
            <span class="mf-stream-title">Download All</span>
            <span class="mf-stream-meta">Fast multi-connection download</span>
          </div>
          <button class="mf-stream-action mf-action-primary" type="button" title="Download All">
            ${DL_ICON_SVG}
            <span>Download</span>
          </button>
        </div>
        <div class="mf-section-header"><span>HLS Stream Options</span></div>
        <div class="mf-stream-item mf-hls-item" data-container="source" data-label="TS file" title="${escapeHtml(cleanTitle)}, ${escapeHtml(tsLabel)}">
          <div class="mf-quality-badge-wrap">
            <span class="mf-quality-badge mf-badge-ts">TS</span>
          </div>
          <div class="mf-stream-info">
            <span class="mf-stream-title">1. ${escapeHtml(cleanTitle)}, ${escapeHtml(tsLabel)}</span>
            <span class="mf-stream-meta">Native transport stream (.ts)${durationStr ? ` · ${escapeHtml(durationStr)}` : ""}</span>
          </div>
          <button class="mf-stream-action mf-action-subtle" type="button" title="Download TS file">
            ${DL_ICON_SVG}
            <span>Download</span>
          </button>
        </div>
        <div class="mf-stream-item mf-hls-item" data-container="mp4" data-label="MP4 file" title="${escapeHtml(cleanTitle)}, ${escapeHtml(mp4Label)}">
          <div class="mf-quality-badge-wrap">
            <span class="mf-quality-badge mf-badge-mp4">MP4</span>
          </div>
          <div class="mf-stream-info">
            <span class="mf-stream-title">2. ${escapeHtml(cleanTitle)}, ${escapeHtml(mp4Label)}</span>
            <span class="mf-stream-meta">MPEG-4 container (.mp4)${durationStr ? ` · ${escapeHtml(durationStr)}` : ""}</span>
          </div>
          <button class="mf-stream-action mf-action-subtle" type="button" title="Download MP4 file">
            ${DL_ICON_SVG}
            <span>Download</span>
          </button>
        </div>
      `;

      const downloadAllItem = list.querySelector("#mf-download-all-item");
      if (downloadAllItem) {
        const btn = downloadAllItem.querySelector(".mf-stream-action");
        if (btn) {
          btn.addEventListener("click", (e) => {
            e.stopPropagation();
            sendStreamPayload(hlsStream.url, true, false, "best", "MP4 file", "mp4");
          });
        }
      }

      list.querySelectorAll(".mf-hls-item").forEach((item) => {
        const btn = item.querySelector(".mf-stream-action");
        if (btn) {
          btn.addEventListener("click", (e) => {
            e.stopPropagation();
            const container = item.getAttribute("data-container") || "mp4";
            const label = item.getAttribute("data-label") || "Video";
            sendStreamPayload(hlsStream.url, true, false, "best", label, container);
          });
        }
      });
      appendMultiVideoSection(list, pageVideos);
      return;
    }

    // 3. FALLBACK FOR DIRECT STREAMS DETECTED VIA NETWORK
    if (!preferPlatformPermalink && detectedStreams.length > 0) {
      const videoStreams = detectedStreams.filter((s) => s.type !== "audio");
      const streamsToRender = videoStreams.length > 0 ? videoStreams : detectedStreams;
      badge.textContent = streamsToRender.length.toString();
      const countEl = floatingRoot.querySelector("#mf-dropdown-count");
      if (countEl) countEl.textContent = `${streamsToRender.length} Streams`;

      list.innerHTML = `
        <div class="mf-section-header"><span>Direct Streams</span></div>
        ${streamsToRender
          .map((stream, idx) => {
            const extMatch = (stream.url || "").match(/\.([a-z0-9]{3,4})(?:\?|$)/i);
            const extStr = (extMatch ? extMatch[1].toUpperCase() : "MP4") + " file";
            let metaStr = extStr;
            if (durationStr) {
              metaStr += `, ${durationStr}`;
            } else if (stream.contentLength > 0) {
              metaStr += ` · ${(stream.contentLength / 1048576).toFixed(1)} MB`;
            }
            const qb = getQualityBadge(extStr, stream.contentType);

            return `
              <div class="mf-stream-item mf-direct-item" data-index="${idx}" title="${escapeHtml(cleanTitle)}, ${escapeHtml(metaStr)}">
                <div class="mf-quality-badge-wrap">
                  <span class="mf-quality-badge ${qb.cls}">${qb.text}</span>
                </div>
                <div class="mf-stream-info">
                  <span class="mf-stream-title">${idx + 1}. ${escapeHtml(cleanTitle)}, ${escapeHtml(metaStr)}</span>
                  <span class="mf-stream-meta">${escapeHtml(stream.contentType || "video/mp4")}${stream.contentLength > 0 ? ` · ${(stream.contentLength / 1048576).toFixed(1)} MB` : ""}</span>
                </div>
                <button class="mf-stream-action mf-action-subtle" type="button" title="Download stream ${idx + 1}">
                  ${DL_ICON_SVG}
                  <span>Download</span>
                </button>
              </div>
            `;
          })
          .join("")}
      `;

      list.querySelectorAll(".mf-direct-item").forEach((item) => {
        const btn = item.querySelector(".mf-stream-action");
        if (btn) {
          btn.addEventListener("click", (e) => {
            e.stopPropagation();
            const idx = parseInt(item.getAttribute("data-index"), 10);
            const selected = streamsToRender[idx];
            if (selected) {
              sendStreamPayload(selected.url, true, false, "best", "Direct Video", "source");
            }
          });
        }
      });
      appendMultiVideoSection(list, pageVideos);
      return;
    }

    // 4. FALLBACK IF FORMATS STILL LOADING
    badge.textContent = "1";
    const fallbackMeta = durationStr
      ? `MP4 file, ${durationStr}`
      : formatFetchInProgress
      ? "Detecting available qualities…"
      : "MP4 file, best available quality";

    list.innerHTML = `
      <div class="mf-stream-item mf-format-item" id="mf-quick-fallback-item">
        <div class="mf-quality-badge-wrap">
          <span class="mf-quality-badge mf-badge-best">AUTO</span>
        </div>
        <div class="mf-stream-info">
          <span class="mf-stream-title">1. ${escapeHtml(cleanTitle)}</span>
          <span class="mf-stream-meta">${escapeHtml(fallbackMeta)}</span>
        </div>
        <button class="mf-stream-action" type="button" title="Download">
          ${DL_ICON_SVG}
          <span>Download</span>
        </button>
      </div>
    `;
    const fallbackItem = list.querySelector("#mf-quick-fallback-item");
    if (fallbackItem) {
      const btn = fallbackItem.querySelector(".mf-stream-action");
      if (btn) {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          sendBestStreamToApp(true, false);
        });
      }
    }
    appendMultiVideoSection(list, pageVideos);
  }

  /**
   * Append a "Videos on This Page" section when multiple <video> elements exist on the page
   */
  function appendMultiVideoSection(list, precomputedVideos = null) {
    if (!list) return;
    const pageVideos = Array.isArray(precomputedVideos) ? precomputedVideos : collectPageVideos();
    if (pageVideos.length <= 1) return;

    const header = document.createElement("div");
    header.className = "mf-section-header";
    header.innerHTML = `<span>Videos on This Page (${pageVideos.length})</span>`;
    list.appendChild(header);

    pageVideos.forEach((pv) => {
      const item = document.createElement("div");
      item.className = "mf-stream-item mf-page-video-item";
      const shortT = pv.title.length > 36 ? pv.title.slice(0, 34) + "…" : pv.title;
      const badgeText = pv.isActive ? "ACTIVE" : `#${pv.index}`;
      const badgeCls = pv.isActive ? "mf-badge-best" : "mf-badge-hd";
      const metaText = pv.durationStr ? `${pv.durationStr} · ${pv.url}` : pv.url;
      item.innerHTML = `
        <div class="mf-quality-badge-wrap">
          <span class="mf-quality-badge ${badgeCls}">${badgeText}</span>
        </div>
        <div class="mf-stream-info">
          <span class="mf-stream-title">${pv.index}. ${escapeHtml(shortT)}</span>
          <span class="mf-stream-meta">${escapeHtml(metaText.length > 48 ? metaText.slice(0, 46) + "…" : metaText)}</span>
        </div>
        <button class="mf-stream-action mf-action-subtle" type="button" title="Download ${escapeHtml(pv.title)}">
          ${DL_ICON_SVG}
          <span>Download</span>
        </button>
      `;
      const btn = item.querySelector(".mf-stream-action");
      if (btn) {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          sendStreamPayload(pv.url, true, false, "best", "Best Quality", "mp4", null, pv.title);
        });
      }
      list.appendChild(item);
    });
  }

  /**
   * Normalize and sanitize media URL before sending to MediaForge.
   * On YouTube, strips &list=RD... radio mixes and sidebar playlists when downloading a single video.
   */
  function cleanMediaUrl(rawUrl, allowPlaylist = false) {
    let cleanUrl = rawUrl || window.location.href;

    // Never strip or overwrite actual media stream URLs (.m3u8, .mpd, direct video files)
    const isDirectStream =
      cleanUrl.includes(".m3u8") ||
      cleanUrl.includes(".mpd") ||
      /\.(mp4|ts|mkv|webm|m4v|m4a|mp3|flv)(\?|$)/i.test(cleanUrl);

    if (isDirectStream) {
      return cleanUrl;
    }

    // Strip local blob: scheme if present; fall back to webpage URL
    if (cleanUrl.startsWith("blob:") || cleanUrl.startsWith("data:")) {
      cleanUrl = window.location.href;
    }

    // Detect MSE blob UUID path on YouTube (e.g. https://www.youtube.com/808f891d-fd4f-44ca-ba53-0d5c58a730c7)
    const isYouTube =
      window.location.hostname.includes("youtube.com") ||
      window.location.hostname.includes("youtu.be");

    if (
      isYouTube &&
      /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(cleanUrl)
    ) {
      cleanUrl = window.location.href;
    }

    // Handle YouTube watch URLs
    try {
      const parsed = new URL(cleanUrl);
      if (parsed.hostname.includes("youtube.com") && parsed.pathname === "/watch") {
        const v = parsed.searchParams.get("v");
        const list = parsed.searchParams.get("list");
        const isRadioMix = list && (list.startsWith("RD") || list.startsWith("UL"));
        if (v && (!allowPlaylist || isRadioMix)) {
          // Retain only the current video ID
          cleanUrl = `https://www.youtube.com/watch?v=${v}`;
        }
      } else if (parsed.hostname.includes("youtu.be")) {
        const videoId = parsed.pathname.slice(1).split("?")[0];
        if (videoId) {
          cleanUrl = `https://www.youtube.com/watch?v=${videoId}`;
        }
      } else if (parsed.hostname.includes("tiktok.com")) {
        // Strip tracking query params on TikTok to retain pure video URL
        cleanUrl = `${parsed.origin}${parsed.pathname}`;
      } else if (parsed.hostname.includes("youtube.com") && parsed.pathname.startsWith("/shorts/")) {
        const shortId = parsed.pathname.split("/shorts/")[1]?.split("/")[0]?.split("?")[0];
        if (shortId) {
          cleanUrl = `https://www.youtube.com/watch?v=${shortId}`;
        }
      }
    } catch (e) {
      // Ignore URL parsing errors
    }

    return cleanUrl;
  }

  /**
   * Send highest priority stream or current page URL to MediaForge
   */
  function sendBestStreamToApp(autoStart, allowPlaylist = false) {
    const host = (window.location.hostname || "").toLowerCase();
    const isYouTube = host.includes("youtube.com") || host.includes("youtu.be");
    const isSupportedPlatform = KNOWN_YTDL_DOMAINS.some((d) => host.includes(d));
    const resolvedPermalink = resolveVideoPermalink(activeVideoElement);

    // Filter out blob: or data: URLs since external downloaders cannot download browser-local memory blobs
    const validStreams = detectedStreams.filter(
      (s) => s.url && !s.url.startsWith("blob:") && !s.url.startsWith("data:")
    );

    let targetUrl = "";
    let topContainer = "mp4";
    const isDedicatedPage = isDedicatedPlatformVideoPage(window.location.href);
    if (isYouTube && getYouTubeVideoIdFromUrl(window.location.href)) {
      // On YouTube watch/shorts/live/embed pages, ALWAYS download the video currently open in the URL bar!
      // Never override with stale detectedStreams (e.g. ads/previews) or player next-button links.
      targetUrl = window.location.href;
    } else if (
      isSupportedPlatform &&
      (isDedicatedPage || (resolvedPermalink && resolvedPermalink !== window.location.href))
    ) {
      // On all known yt-dlp platforms (Facebook, TikTok, Instagram, X, Vimeo, Twitch, Reddit, Bilibili,
      // Dailymotion), prefer the canonical dedicated page URL or resolved feed permalink over raw
      // preloaded/ad/video-only CDN streams!
      targetUrl = resolvedPermalink || window.location.href;
    } else if (validStreams.length > 0) {
      // detectedStreams is ordered newest-first so first HLS match / index 0 is the currently playing episode/video
      const hls = validStreams.find((s) => s.type === "hls" || (s.url && s.url.includes(".m3u8")));
      targetUrl = (hls || validStreams[0]).url;
    } else if (activeVideoElement) {
      const src = activeVideoElement.currentSrc || activeVideoElement.src || "";
      if (src && !src.startsWith("blob:") && !src.startsWith("data:")) {
        targetUrl = src;
      }
    }

    if (!targetUrl) {
      if (isSupportedPlatform || (resolvedPermalink && resolvedPermalink !== window.location.href)) {
        targetUrl = resolvedPermalink || window.location.href;
      } else {
        showToast("Please press Play on the video to start download");
        return;
      }
    }

    const topQuality = detectedFormats.length > 0 ? detectedFormats[0].quality : "best";
    const topLabel = detectedFormats.length > 0 ? detectedFormats[0].label : "";
    if (detectedFormats.length > 0 && detectedFormats[0].ext) {
      topContainer = detectedFormats[0].ext;
    }
    const topFormatId = detectedFormats.length > 0 ? detectedFormats[0].format_id : null;
    const topFilesize = detectedFormats.length > 0 ? (detectedFormats[0].filesize || 0) : 0;
    sendStreamPayload(targetUrl, autoStart, allowPlaylist, topQuality, topLabel, topContainer, topFormatId, "", topFilesize);
  }

  /**
   * Relay download payload to background script
   */
  function sendStreamPayload(
    url,
    autoStart,
    allowPlaylist = false,
    quality = "best",
    qualityLabel = "",
    container = "best",
    formatId = null,
    overrideTitle = "",
    filesize = 0
  ) {
    const cleanUrl = cleanMediaUrl(url, allowPlaylist);
    const cleanTitle = overrideTitle || getCleanTitle(activeVideoElement);

    const isAudio = quality === "audio" || (container && ["m4a", "mp3", "aac", "opus", "flac", "wav", "ogg"].includes(String(container).toLowerCase()));
    const payload = {
      url: cleanUrl,
      page_url: window.location.href,
      title: cleanTitle,
      cookies: document.cookie || "",
      auto_start: autoStart,
      allow_playlist: allowPlaylist,
      quality: quality || "best",
      quality_label: qualityLabel || "",
      format_id: formatId || null,
      container: container || "best",
      filesize: filesize > 0 ? filesize : null,
      mode: isAudio ? "audio" : "video",
      action: autoStart ? "download" : "analyze",
      skip_archive: false,
    };

    safeSendMessage(
      {
        action: "SEND_DOWNLOAD",
        payload: payload,
      },
      (resp) => {
        const qText =
          quality && quality !== "best" && quality !== "audio"
            ? `${quality}p`
            : quality === "audio"
            ? "Audio"
            : qualityLabel || "";
        const msg = qText ? `✓ Sent ${qText} to MediaForge!` : "✓ Sent to MediaForge!";
        showToast(resp && resp.success ? msg : resp ? resp.error : msg);
        if (isPanelOpen && floatingRoot) {
          isPanelOpen = false;
          floatingRoot.querySelector(".mf-floating-panel").classList.remove("open");
        }
      }
    );
  }

  /**
   * Display floating feedback toast
   */
  function showToast(text) {
    if (!floatingRoot) return;
    const toast = floatingRoot.querySelector("#mf-toast");
    if (!toast) return;
    toast.textContent = text;
    toast.classList.add("show");
    setTimeout(() => {
      toast.classList.remove("show");
    }, 2800);
  }

  function handleFullscreenChange() {
    if (!floatingRoot) return;
    if (document.fullscreenElement) {
      document.fullscreenElement.appendChild(floatingRoot);
    } else {
      document.body.appendChild(floatingRoot);
    }
    updatePanelPosition();
  }

  function escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text || "";
    return div.innerHTML;
  }

  // Start initialization
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();

