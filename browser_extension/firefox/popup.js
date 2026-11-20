/**
 * MediaForge Video Downloader - Extension Popup Script
 */

document.addEventListener("DOMContentLoaded", async () => {
  const statusIndicator = document.getElementById("mf-status-indicator");
  const statusText = document.getElementById("mf-status-text");
  const mediaCount = document.getElementById("mf-media-count");
  const streamsList = document.getElementById("mf-streams-list");
  const emptyState = document.getElementById("mf-empty-state");
  const btnDownloadAll = document.getElementById("mf-btn-download-all");
  const btnCount = document.getElementById("mf-btn-count");
  const btnRefresh = document.getElementById("mf-btn-refresh");
  const btnOpenApp = document.getElementById("mf-btn-open-app");
  const domainTag = document.getElementById("mf-domain-tag");
  const heroTitle = document.getElementById("mf-hero-title");

  let activeTab = null;
  let detectedStreams = [];
  let detectedFormats = [];
  let pageVideos = [];
  let activeVideoUrl = "";
  let activeVideoTitle = "";

  // Query active tab
  const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
  if (tabs && tabs.length > 0) {
    activeTab = tabs[0];
    updateTabHero();
  }

  function updateTabHero() {
    if (!activeTab) return;
    if (domainTag && activeTab.url) {
      try {
        const u = new URL(activeTab.url);
        domainTag.textContent = u.hostname.replace(/^www\./i, "");
      } catch (e) {
        domainTag.textContent = "Web Page";
      }
    }
    if (heroTitle && activeTab.title) {
      const clean = activeTab.title
        .replace(/\s*-\s*YouTube$/i, "")
        .replace(/\s*\|\s*SabayFlix.*$/i, "")
        .trim();
      heroTitle.textContent = clean || activeTab.title;
    }
  }

  // Quality badge classification matching Fluent design system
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
    } catch (e) {}
  }

  // Check desktop app connection
  async function checkBridge() {
    safeSendMessage({ action: "CHECK_BRIDGE" }, (resp) => {
      if (resp && resp.connected) {
        statusIndicator.className = "mf-status-pill connected";
        if (resp.ws_connected) {
          statusText.textContent = `WebSocket Live (Port ${resp.ws_port || resp.port})`;
        } else {
          statusText.textContent = `Connected (Port ${resp.port})`;
        }
      } else {
        statusIndicator.className = "mf-status-pill disconnected";
        statusText.textContent = "App Not Running";
      }
    });
  }

  function safeSendTabMessage(tabId, message, callback) {
    try {
      if (typeof chrome === "undefined" || !chrome.tabs || !chrome.tabs.sendMessage) {
        if (typeof callback === "function") callback(null);
        return;
      }
      chrome.tabs.sendMessage(tabId, message, (response) => {
        if (chrome.runtime.lastError) {
          void chrome.runtime.lastError.message;
          if (typeof callback === "function") callback(null);
          return;
        }
        if (typeof callback === "function") callback(response);
      });
    } catch (e) {
      if (typeof callback === "function") callback(null);
    }
  }

  const KNOWN_YTDL_DOMAINS = [
    "youtube.com", "youtu.be", "tiktok.com", "vimeo.com", "twitter.com", "x.com",
    "instagram.com", "facebook.com", "fb.watch", "reddit.com", "twitch.tv",
    "dailymotion.com", "bilibili.com", "soundcloud.com", "pinterest.com"
  ];

  function isSupportedPlatformUrl(rawUrl) {
    try {
      const host = new URL(rawUrl || "").hostname.toLowerCase();
      return KNOWN_YTDL_DOMAINS.some((d) => host.includes(d));
    } catch (e) {
      return false;
    }
  }

  // Load media or format ladder for current tab
  function loadMedia() {
    if (!activeTab) return;
    updateTabHero();

    safeSendTabMessage(activeTab.id, { action: "GET_PAGE_VIDEOS" }, (vResp) => {
      let pageFormats = [];
      if (vResp && Array.isArray(vResp.videos)) {
        pageVideos = vResp.videos;
        activeVideoUrl = vResp.activeUrl || "";
        activeVideoTitle = vResp.activeTitle || "";
        if (Array.isArray(vResp.formats) && vResp.formats.length > 0) {
          pageFormats = vResp.formats;
        }
        if (heroTitle && activeVideoTitle) {
          heroTitle.textContent = activeVideoTitle;
        }
      } else {
        pageVideos = [];
        activeVideoUrl = "";
        activeVideoTitle = "";
      }

      const targetVideoUrl = activeVideoUrl || cleanMediaUrl(activeTab.url);
      const preferPlatformFormats = isSupportedPlatformUrl(activeTab.url) || isSupportedPlatformUrl(targetVideoUrl);

      // 0ms fast-path: if content.js already extracted YouTube's full in-page format ladder,
      // render immediately without waiting 3-10s for backend yt-dlp extraction!
      if (preferPlatformFormats && pageFormats.length > 0) {
        detectedFormats = pageFormats;
        renderFormats();
        return;
      }

      safeSendMessage({ action: "GET_TAB_MEDIA", tabId: activeTab.id }, (resp) => {
        detectedStreams = (resp && Array.isArray(resp.media)) ? resp.media : [];
        if (detectedStreams.length > 0 && !preferPlatformFormats) {
          renderStreams();
        } else {
          // On known yt-dlp platforms (YouTube, Facebook, TikTok, Instagram, X, Vimeo, Twitch, Reddit,
          // Bilibili, Dailymotion), always resolve formats for the active video permalink FIRST so
          // preloaded/ad network streams in tabMediaStore never hijack the popup!
          safeSendMessage(
            { action: "GET_VIDEO_FORMATS", url: targetVideoUrl, page_url: activeTab.url, tabId: activeTab.id },
            (fResp) => {
              if (fResp && Array.isArray(fResp.formats) && fResp.formats.length > 0) {
                detectedFormats = fResp.formats;
                renderFormats();
              } else if (preferPlatformFormats && targetVideoUrl) {
                detectedFormats = [
                  {
                    index: 1,
                    quality: "best",
                    ext: "mp4",
                    label: "Best available quality (MP4)",
                    format_id: null,
                  },
                ];
                renderFormats();
              } else {
                renderStreams();
              }
            }
          );
        }
      });
    });
  }

  // Render formats ladder matching IDM
  function renderFormats() {
    const videoCount = detectedFormats.filter(f => f.quality !== "audio").length;
    const count = videoCount > 0 ? videoCount : detectedFormats.length;
    mediaCount.textContent = `${count} ${count === 1 ? "stream" : "streams"}`;
    btnCount.textContent = count;
    btnDownloadAll.disabled = count === 0 && pageVideos.length === 0;

    if (count === 0) {
      streamsList.querySelectorAll(".mf-card, .mf-page-videos-header").forEach(el => el.remove());
      if (pageVideos.length > 0) {
        emptyState.style.display = "none";
        renderPageVideosSection(true);
      } else {
        emptyState.style.display = "flex";
      }
      return;
    }

    emptyState.style.display = "none";
    streamsList.querySelectorAll(".mf-card, .mf-page-videos-header").forEach(el => el.remove());

    const title = activeVideoTitle || (activeTab ? activeTab.title.replace(/\s*-\s*YouTube$/i, "").trim() : "Web Video");
    const targetUrl = activeVideoUrl || cleanMediaUrl(activeTab ? activeTab.url : "");

    detectedFormats.forEach((item) => {
      const qb = getQualityBadge(item.label, item.quality);
      const card = document.createElement("div");
      card.className = "mf-card";
      card.innerHTML = `
        <div class="mf-quality-badge-wrap">
          <span class="mf-quality-badge ${qb.cls}">${qb.text}</span>
        </div>
        <div class="mf-card-info">
          <span class="mf-card-title">${item.index}. ${escapeHtml(title)}</span>
          <span class="mf-card-meta">${escapeHtml(item.label)}</span>
        </div>
        <button class="mf-card-btn" type="button" title="Download ${escapeHtml(item.label)}">
          <svg class="mf-btn-icon" viewBox="0 0 16 16" fill="currentColor">
            <path d="M8 11.5l-3.5-3.5h2V3h3v5h2L8 11.5zm-5 2h10v1.5H3v-1.5z"/>
          </svg>
          <span>Download</span>
        </button>
      `;

      const downloadBtn = card.querySelector(".mf-card-btn");
      if (downloadBtn) {
        downloadBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          const payload = {
            url: targetUrl,
            page_url: activeTab ? activeTab.url : "",
            title: title,
            quality: item.quality,
            quality_label: item.label,
            format_id: item.format_id || null,
            container: item.ext || "mp4",
            filesize: item.filesize > 0 ? item.filesize : null,
            auto_start: true,
            allow_playlist: false,
            action: "download",
            skip_archive: false
          };
          safeSendMessage({ action: "SEND_DOWNLOAD", payload }, (resp) => {
            if (resp && resp.success) {
              window.close();
            } else {
              alert(resp ? resp.error : "Failed to connect to MediaForge");
            }
          });
        });
      }

      streamsList.appendChild(card);
    });

    if (pageVideos.length > 1) {
      renderPageVideosSection(false);
    }
  }

  // Render stream items
  function renderStreams() {
    const rawTitle = activeVideoTitle || (activeTab ? activeTab.title : "Web Video");
    const title = rawTitle
      .replace(/\s*\|\s*SabayFlix.*$/i, "")
      .replace(/\s*-\s*SabayFlix.*$/i, "")
      .replace(/\s*\|\s*Sabay.*$/i, "")
      .replace(/\s*-\s*YouTube.*$/i, "")
      .replace(/\s*\|\s*KissKH.*$/i, "")
      .replace(/\s*\|\s*DramaBox.*$/i, "")
      .replace(/\s*\|\s*FlickReels.*$/i, "")
      .trim() || rawTitle;

    const hlsStream = detectedStreams.find(s => s.type === "hls" || (s.url && s.url.includes(".m3u8")));

    if (hlsStream) {
      mediaCount.textContent = "2 streams";
      btnCount.textContent = "2";
      btnDownloadAll.disabled = false;
      emptyState.style.display = "none";
      streamsList.querySelectorAll(".mf-card, .mf-page-videos-header").forEach(el => el.remove());

      const formats = [
        { label: "TS file", container: "source", sub: "Native transport stream (.ts)", badge: "TS", cls: "mf-badge-ts" },
        { label: "MP4 file", container: "mp4", sub: "MPEG-4 container (.mp4)", badge: "MP4", cls: "mf-badge-mp4" }
      ];

      formats.forEach((fmt, i) => {
        const card = document.createElement("div");
        card.className = "mf-card";
        card.innerHTML = `
          <div class="mf-quality-badge-wrap">
            <span class="mf-quality-badge ${fmt.cls}">${fmt.badge}</span>
          </div>
          <div class="mf-card-info">
            <span class="mf-card-title">${i + 1}. ${escapeHtml(title)}, ${escapeHtml(fmt.label)}</span>
            <span class="mf-card-meta">${escapeHtml(fmt.sub)}</span>
          </div>
          <button class="mf-card-btn" type="button" title="Download ${escapeHtml(fmt.label)}">
            <svg class="mf-btn-icon" viewBox="0 0 16 16" fill="currentColor">
              <path d="M8 11.5l-3.5-3.5h2V3h3v5h2L8 11.5zm-5 2h10v1.5H3v-1.5z"/>
            </svg>
            <span>Download</span>
          </button>
        `;
        const downloadBtn = card.querySelector(".mf-card-btn");
        if (downloadBtn) {
          downloadBtn.addEventListener("click", (e) => {
            e.stopPropagation();
            downloadStreamWithContainer(hlsStream, fmt.container, fmt.label, title);
          });
        }
        streamsList.appendChild(card);
      });
      if (pageVideos.length > 1) {
        renderPageVideosSection(false);
      }
      return;
    }

    const count = detectedStreams.length;
    mediaCount.textContent = `${count} ${count === 1 ? "stream" : "streams"}`;
    btnCount.textContent = count;
    btnDownloadAll.disabled = count === 0 && pageVideos.length === 0;

    if (count === 0) {
      streamsList.querySelectorAll(".mf-card, .mf-page-videos-header").forEach(el => el.remove());
      if (pageVideos.length > 0) {
        emptyState.style.display = "none";
        renderPageVideosSection(true);
      } else {
        emptyState.style.display = "flex";
      }
      return;
    }

    emptyState.style.display = "none";
    streamsList.querySelectorAll(".mf-card, .mf-page-videos-header").forEach(el => el.remove());

    detectedStreams.forEach((stream, idx) => {
      const card = document.createElement("div");
      card.className = "mf-card";

      let sizeStr = "";
      if (stream.contentLength > 0) {
        sizeStr = ` · ${(stream.contentLength / 1048576).toFixed(1)} MB`;
      }

      const formatStr = stream.format || "Video Stream";
      const qb = getQualityBadge(formatStr, stream.contentType);

      card.innerHTML = `
        <div class="mf-quality-badge-wrap">
          <span class="mf-quality-badge ${qb.cls}">${qb.text}</span>
        </div>
        <div class="mf-card-info">
          <span class="mf-card-title">${idx + 1}. ${escapeHtml(title)}</span>
          <span class="mf-card-meta">${escapeHtml(formatStr)}${sizeStr}</span>
        </div>
        <button class="mf-card-btn" type="button" title="Download stream ${idx + 1}">
          <svg class="mf-btn-icon" viewBox="0 0 16 16" fill="currentColor">
            <path d="M8 11.5l-3.5-3.5h2V3h3v5h2L8 11.5zm-5 2h10v1.5H3v-1.5z"/>
          </svg>
          <span>Download</span>
        </button>
      `;

      const downloadBtn = card.querySelector(".mf-card-btn");
      if (downloadBtn) {
        downloadBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          downloadStream(stream);
        });
      }

      streamsList.appendChild(card);
    });

    if (pageVideos.length > 1) {
      renderPageVideosSection(false);
    }
  }

  function renderPageVideosSection(isPrimary) {
    if (!pageVideos || pageVideos.length === 0) return;

    if (isPrimary) {
      const vCount = pageVideos.length;
      mediaCount.textContent = `${vCount} ${vCount === 1 ? "video" : "videos"}`;
      btnCount.textContent = vCount;
      btnDownloadAll.disabled = false;
    }

    const header = document.createElement("div");
    header.className = "mf-page-videos-header";
    header.style.cssText = "padding:8px 10px 4px;font-size:11px;font-weight:700;color:#8aa4ff;text-transform:uppercase;letter-spacing:0.4px;";
    header.textContent = `Videos on This Page (${pageVideos.length})`;
    streamsList.appendChild(header);

    pageVideos.forEach((pv) => {
      const card = document.createElement("div");
      card.className = "mf-card";
      const durStr = pv.duration > 0 ? ` · ${Math.round(pv.duration)}s` : "";
      const activeBadge = pv.isActive ? "ACTIVE" : `#${pv.index}`;
      const badgeCls = pv.isActive ? "mf-badge-1080" : "mf-badge-hd";

      card.innerHTML = `
        <div class="mf-quality-badge-wrap">
          <span class="mf-quality-badge ${badgeCls}">${escapeHtml(activeBadge)}</span>
        </div>
        <div class="mf-card-info">
          <span class="mf-card-title">${pv.index}. ${escapeHtml(pv.title || "Video")}</span>
          <span class="mf-card-meta">${escapeHtml(pv.url)}${durStr}</span>
        </div>
        <button class="mf-card-btn" type="button" title="Download ${escapeHtml(pv.title || "Video")}">
          <svg class="mf-btn-icon" viewBox="0 0 16 16" fill="currentColor">
            <path d="M8 11.5l-3.5-3.5h2V3h3v5h2L8 11.5zm-5 2h10v1.5H3v-1.5z"/>
          </svg>
          <span>Download</span>
        </button>
      `;

      const downloadBtn = card.querySelector(".mf-card-btn");
      if (downloadBtn) {
        downloadBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          const payload = {
            url: pv.url,
            page_url: activeTab ? activeTab.url : pv.url,
            title: pv.title || (activeTab ? activeTab.title : "Web Video"),
            quality: "best",
            container: "mp4",
            auto_start: true,
            allow_playlist: false,
            action: "download",
            skip_archive: false
          };
          safeSendMessage({ action: "SEND_DOWNLOAD", payload }, (resp) => {
            if (resp && resp.success) {
              window.close();
            } else {
              alert(resp ? resp.error : "Failed to connect to MediaForge");
            }
          });
        });
      }

      streamsList.appendChild(card);
    });
  }

  function downloadStreamWithContainer(stream, container, qualityLabel, title) {
    const cleanUrl = cleanMediaUrl(stream.url, false);
    const payload = {
      url: cleanUrl,
      page_url: activeTab ? activeTab.url : "",
      title: title || (activeTab ? activeTab.title : "Web Video"),
      container: container || "best",
      quality_label: qualityLabel || "",
      quality: "best",
      auto_start: true,
      allow_playlist: false,
      action: "download",
      skip_archive: false
    };

    safeSendMessage({ action: "SEND_DOWNLOAD", payload }, (resp) => {
      if (resp && resp.success) {
        window.close();
      } else {
        alert(resp ? resp.error : "Failed to connect to MediaForge");
      }
    });
  }

  function cleanMediaUrl(rawUrl, allowPlaylist = false) {
    let cleanUrl = rawUrl || (activeTab ? activeTab.url : "");
    if (!cleanUrl || cleanUrl.startsWith("blob:") || cleanUrl.startsWith("data:")) {
      cleanUrl = activeTab ? activeTab.url : "";
    }
    if (/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(cleanUrl)) {
      cleanUrl = activeTab ? activeTab.url : "";
    }
    try {
      const parsed = new URL(cleanUrl);
      if (parsed.hostname.includes("youtube.com") && parsed.pathname === "/watch") {
        const v = parsed.searchParams.get("v");
        const list = parsed.searchParams.get("list");
        const isRadioMix = list && (list.startsWith("RD") || list.startsWith("UL"));
        if (v && (!allowPlaylist || isRadioMix)) {
          cleanUrl = `https://www.youtube.com/watch?v=${v}`;
        }
      } else if (parsed.hostname.includes("youtu.be")) {
        const videoId = parsed.pathname.slice(1).split("?")[0];
        if (videoId) {
          cleanUrl = `https://www.youtube.com/watch?v=${videoId}`;
        }
      } else if (parsed.hostname.includes("youtube.com") && parsed.pathname.startsWith("/shorts/")) {
        const shortId = parsed.pathname.split("/shorts/")[1]?.split("/")[0]?.split("?")[0];
        if (shortId) {
          cleanUrl = `https://www.youtube.com/watch?v=${shortId}`;
        }
      } else if (parsed.hostname.includes("tiktok.com")) {
        cleanUrl = `${parsed.origin}${parsed.pathname}`;
      }
    } catch (e) {}
    return cleanUrl;
  }

  // Send single stream to MediaForge
  function downloadStream(stream, allowPlaylist = false) {
    const cleanUrl = cleanMediaUrl(stream.url, allowPlaylist);
    const payload = {
      url: cleanUrl,
      page_url: activeTab ? activeTab.url : "",
      title: activeTab ? activeTab.title : "Web Video",
      auto_start: true,
      allow_playlist: allowPlaylist,
      action: "download",
      skip_archive: false
    };

    safeSendMessage({ action: "SEND_DOWNLOAD", payload }, (resp) => {
      if (resp && resp.success) {
        window.close();
      } else {
        alert(resp ? resp.error : "Failed to connect to MediaForge");
      }
    });
  }

  // Download all streams
  btnDownloadAll.addEventListener("click", () => {
    if (detectedFormats.length > 0) {
      const first = detectedFormats[0];
      const payload = {
        url: activeVideoUrl || cleanMediaUrl(activeTab ? activeTab.url : ""),
        page_url: activeTab ? activeTab.url : "",
        title: activeVideoTitle || (activeTab ? activeTab.title : "Web Video"),
        quality: first.quality,
        quality_label: first.label,
        format_id: first.format_id || null,
        container: first.ext || "mp4",
        auto_start: true,
        allow_playlist: false,
        action: "download",
        skip_archive: false
      };
      safeSendMessage({ action: "SEND_DOWNLOAD", payload }, (resp) => {
        if (resp && resp.success) {
          window.close();
        }
      });
    } else if (detectedStreams.length > 0) {
      detectedStreams.forEach(stream => {
        downloadStream(stream);
      });
    } else if (pageVideos.length > 0) {
      pageVideos.forEach((pv) => {
        const payload = {
          url: pv.url,
          page_url: activeTab ? activeTab.url : pv.url,
          title: pv.title || (activeTab ? activeTab.title : "Web Video"),
          quality: "best",
          container: "mp4",
          auto_start: true,
          allow_playlist: false,
          action: "download",
          skip_archive: false
        };
        safeSendMessage({ action: "SEND_DOWNLOAD", payload }, () => {});
      });
      window.close();
    }
  });

  btnRefresh.addEventListener("click", () => {
    checkBridge();
    loadMedia();
  });

  btnOpenApp.addEventListener("click", () => {
    // Ping bridge to bring window to front
    safeSendMessage({
      action: "SEND_DOWNLOAD",
      payload: {
        url: activeVideoUrl || (activeTab ? activeTab.url : ""),
        title: activeVideoTitle || (activeTab ? activeTab.title : ""),
        action: "analyze",
        auto_start: false
      }
    }, () => {
      window.close();
    });
  });

  function escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text || "";
    return div.innerHTML;
  }

  // Interception toggle
  const interceptToggle = document.getElementById("mf-intercept-toggle");
  if (interceptToggle) {
    safeSendMessage({ action: "GET_INTERCEPTION_STATUS" }, (res) => {
      if (res && typeof res.enabled === "boolean") {
        interceptToggle.checked = res.enabled;
      }
    });
    interceptToggle.addEventListener("change", () => {
      safeSendMessage({ action: "SET_INTERCEPTION_STATUS", enabled: interceptToggle.checked });
    });
  }

  // Initial load
  checkBridge();
  loadMedia();
});
