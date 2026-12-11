// YouTube to TikTok 24/7 Web App Client
class App {
  constructor() {
    this.currentTab = "dashboard";
    this.resolvedChannelData = null;
    this.activeVideoDetailId = null;
    this.refreshTimer = null;
    this.latestUpdateInfo = null;
    this.init();
  }

  init() {
    this.setupEventListeners();
    this.checkOnboardingState();
    this.loadDashboard();
    this.startPolling();
  }

  setupEventListeners() {
    // Navigation tabs
    document.querySelectorAll(".nav-tab-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        const tab = btn.dataset.tab;
        this.switchTab(tab);
      });
    });

    // Check URL parameters (e.g. from TikTok OAuth redirect)
    const urlParams = new URLSearchParams(window.location.search);
    if (urlParams.get("tiktok_connected") === "true") {
      this.showToast("Kết nối tài khoản TikTok thành công!", "success");
      window.history.replaceState({}, document.title, window.location.pathname);
    } else if (urlParams.get("tiktok_error")) {
      this.showToast(`Lỗi kết nối TikTok: ${urlParams.get("tiktok_error")}`, "error");
      window.history.replaceState({}, document.title, window.location.pathname);
    }
  }

  checkOnboardingState() {
    const dismissed = localStorage.getItem("yt2tiktok_onboarding_dismissed");
    const guideEl = document.getElementById("onboarding-guide");
    if (guideEl && dismissed === "true") {
      guideEl.style.display = "none";
    }
  }

  dismissOnboarding() {
    const guideEl = document.getElementById("onboarding-guide");
    if (guideEl) {
      guideEl.style.display = "none";
      localStorage.setItem("yt2tiktok_onboarding_dismissed", "true");
    }
  }

  async fetchWithAuth(url, options = {}) {
    options.headers = options.headers || {};
    if (!(options.body instanceof FormData) && !options.headers["Content-Type"]) {
      options.headers["Content-Type"] = "application/json";
    }

    try {
      const resp = await fetch(url, options);
      return resp;
    } catch (err) {
      throw err;
    }
  }

  switchTab(tabName) {
    this.currentTab = tabName;
    document.querySelectorAll(".nav-tab-btn").forEach(btn => {
      btn.classList.toggle("active", btn.dataset.tab === tabName);
    });
    document.querySelectorAll(".tab-pane").forEach(pane => {
      pane.classList.toggle("active", pane.id === `tab-${tabName}`);
    });

    if (tabName === "dashboard") this.loadDashboard();
    else if (tabName === "channels") this.loadChannels();
    else if (tabName === "videos") this.loadVideos();
    else if (tabName === "settings") this.loadSettings();
  }

  startPolling() {
    if (this.refreshTimer) clearInterval(this.refreshTimer);
    this.refreshTimer = setInterval(() => {
      if (this.currentTab === "dashboard") this.loadDashboard(true);
      else if (this.currentTab === "videos") this.loadVideos(true);
      else if (this.currentTab === "channels") this.loadChannels(true);
    }, 5000);
  }

  stopPolling() {
    if (this.refreshTimer) {
      clearInterval(this.refreshTimer);
      this.refreshTimer = null;
    }
  }

  // -------------------------------------------------------------
  // Dashboard Tab
  // -------------------------------------------------------------
  async loadDashboard(silent = false) {
    try {
      const res = await this.fetchWithAuth("/api/system/status");
      if (!res.ok) return;
      const data = await res.json();

      const managementAddress = `127.0.0.1:${window.location.port || "80"}`;
      const addressBadge = document.getElementById("management-address");
      const addressChip = document.getElementById("management-address-chip");
      const websubPortChip = document.getElementById("websub-port-chip");
      if (addressBadge) addressBadge.textContent = `● ${managementAddress}`;
      if (addressChip) addressChip.textContent = managementAddress;
      if (websubPortChip) websubPortChip.textContent = `${data.websub_port} (Cô lập)`;

      // Top Status Bar Updates
      const tunnelEl = document.getElementById("val-tunnel-status");
      const dotTunnel = document.getElementById("dot-tunnel");
      if (data.webhook_base_url) {
        if (tunnelEl) tunnelEl.textContent = data.webhook_base_url.replace("https://", "");
        if (dotTunnel) dotTunnel.className = "status-dot green";
      } else {
        if (tunnelEl) tunnelEl.textContent = "Chưa cấu hình";
        if (dotTunnel) dotTunnel.className = "status-dot amber";
      }

      const topChannels = document.getElementById("top-stat-channels");
      if (topChannels) topChannels.textContent = `${data.active_channels}/${data.total_channels}`;

      const pendingQueue = (data.queue_stats?.queued || 0) + (data.queue_stats?.downloading || 0) + (data.queue_stats?.processing || 0) + (data.queue_stats?.ready || 0) + (data.queue_stats?.uploading || 0);
      const topQueue = document.getElementById("top-stat-queue");
      if (topQueue) topQueue.textContent = pendingQueue;

      const topMode = document.getElementById("top-stat-mode");
      if (topMode) topMode.textContent = data.dry_run ? "Dry-Run" : "Đăng thật";

      const dryRunBadge = document.getElementById("dry-run-indicator");
      if (dryRunBadge) dryRunBadge.style.display = data.dry_run ? "inline-block" : "none";

      const headerVer = document.getElementById("header-version");
      if (headerVer) headerVer.textContent = `v${data.app_version}`;

      // Stat cards
      document.getElementById("stat-active-channels").textContent = `${data.active_channels} / ${data.total_channels}`;
      document.getElementById("stat-total-videos").textContent = data.total_videos;
      document.getElementById("stat-queue-pending").textContent = pendingQueue;

      const publishedCount = (data.queue_stats?.published || 0) + (data.queue_stats?.draft || 0);
      document.getElementById("stat-published").textContent = publishedCount;

      // Storage
      const storage = data.storage_usage;
      const storagePercent = Math.min(100, Math.round((storage.used_gb / storage.max_limit_gb) * 100));
      document.getElementById("storage-percent-badge").textContent = `${storagePercent}%`;
      document.getElementById("storage-progress-bar").style.width = `${storagePercent}%`;
      document.getElementById("storage-used-gb").textContent = `${storage.used_gb} GB`;
      document.getElementById("storage-max-gb").textContent = `${storage.max_limit_gb} GB`;
      document.getElementById("storage-free-gb").textContent = `${storage.free_disk_gb} GB`;
      document.getElementById("storage-policy-desc").textContent = `Chính sách: ${storage.retention_policy} · chỉ áp dụng sau khi TikTok xác minh đã đăng`;

      // Quota
      const quota = data.quota_stats;
      const quotaPercent = Math.min(100, Math.round((quota.units_used / quota.units_limit) * 100));
      document.getElementById("quota-progress-bar").style.width = `${quotaPercent}%`;
      document.getElementById("quota-used").textContent = quota.units_used.toLocaleString();
      document.getElementById("quota-projected").textContent = quota.projected_end_of_day.toLocaleString();

      const quotaBadge = document.getElementById("quota-status-badge");
      if (quota.quota_exceeded) {
        quotaBadge.className = "badge badge-danger";
        quotaBadge.textContent = "Vượt hạn mức";
      } else if (quota.warning_threshold) {
        quotaBadge.className = "badge badge-warning";
        quotaBadge.textContent = "Sắp hết";
      } else {
        quotaBadge.className = "badge badge-success";
        quotaBadge.textContent = "Bình thường";
      }

      // Workers status
      const pollerBadge = document.getElementById("worker-poller-status");
      pollerBadge.className = data.workers.poller_status === "running" ? "badge badge-success" : "badge badge-danger";
      pollerBadge.textContent = data.workers.poller_status === "running" ? "Đang chạy" : "Đã dừng";

      const queueBadge = document.getElementById("worker-queue-status");
      queueBadge.className = data.workers.queue_worker_status === "running" ? "badge badge-success" : "badge badge-danger";
      queueBadge.textContent = data.workers.queue_worker_status === "running" ? "Đang chạy" : "Đã dừng";

      if (data.workers.last_poller_run) {
        document.getElementById("worker-poller-last").textContent = `Lần chạy cuối: ${new Date(data.workers.last_poller_run).toLocaleTimeString()}`;
      }
      if (data.workers.last_worker_run) {
        document.getElementById("worker-queue-last").textContent = `Lần chạy cuối: ${new Date(data.workers.last_worker_run).toLocaleTimeString()}`;
      }

      // Recent Errors Table
      const errorBody = document.getElementById("recent-errors-body");
      if (data.recent_errors && data.recent_errors.length > 0) {
        errorBody.innerHTML = data.recent_errors.map(err => `
          <tr>
            <td style="font-size: 0.75rem; color: var(--text-muted);">${new Date(err.timestamp).toLocaleTimeString()}</td>
            <td><code>${err.video_id || "Hệ thống"}</code></td>
            <td><span class="badge badge-warning">${err.step}</span></td>
            <td style="color: var(--danger); font-size: 0.8rem; word-break: break-word;">${err.message}</td>
          </tr>
        `).join("");
      } else {
        errorBody.innerHTML = `<tr><td colspan="4" style="text-align: center; color: var(--text-muted); padding: 1.5rem;">Không có lỗi nào gần đây</td></tr>`;
      }

      if (!silent) {
        this.discoverGenLoginProfiles();
      }

    } catch (e) {
      console.error("Dashboard error:", e);
    }
  }

  // -------------------------------------------------------------
  // Channels Tab
  // -------------------------------------------------------------
  async loadChannels(silent = false) {
    try {
      const res = await this.fetchWithAuth("/api/channels");
      if (!res.ok) return;
      const channels = await res.json();

      const tbody = document.getElementById("channels-table-body");
      if (!channels || channels.length === 0) {
        tbody.innerHTML = `<tr><td colspan="8" style="text-align: center; padding: 3rem; color: var(--text-muted);">Chưa có kênh nào được theo dõi. Hãy bấm "+ Thêm kênh mới" để bắt đầu.</td></tr>`;
        return;
      }

      tbody.innerHTML = channels.map(ch => {
        let websubBadge = `<span class="badge badge-muted">${ch.webhook_status}</span>`;
        if (ch.webhook_status === "active") websubBadge = `<span class="badge badge-success">Active 🟢</span>`;
        else if (ch.webhook_status === "pending") websubBadge = `<span class="badge badge-warning">Pending 🟡</span>`;
        else if (ch.webhook_status === "failed") websubBadge = `<span class="badge badge-danger">Failed 🔴</span>`;

        let apiBadge = `<span class="badge badge-success">OK</span>`;
        if (ch.api_status === "quota_exceeded") apiBadge = `<span class="badge badge-danger">Hết Quota</span>`;
        else if (ch.api_status === "error") apiBadge = `<span class="badge badge-warning">Lỗi API</span>`;

        const lastDetected = ch.last_detected_at ? new Date(ch.last_detected_at).toLocaleString() : "Chưa có";

        return `
          <tr>
            <td>
              <div style="display: flex; gap: 0.75rem; align-items: center;">
                <img src="${ch.thumbnail_url || ''}" style="width: 38px; height: 38px; border-radius: 50%; object-fit: cover; background: #e2e8f0;">
                <div>
                  <div style="font-weight: 700;">${ch.title}</div>
                  <div style="font-size: 0.75rem; color: var(--text-muted);">${ch.handle || ''}</div>
                </div>
              </div>
            </td>
            <td>
              <code>${ch.channel_id}</code>
              <div style="margin-top: 0.35rem;">
                <select class="form-control" style="font-size: 0.72rem; padding: 0.2rem 0.35rem; height: auto;" onchange="app.updateChannelDownloadMode(${ch.id}, this.value)" title="Chế độ tải video của kênh">
                  <option value="direct_only" ${(ch.download_mode || "direct_only") === "direct_only" ? "selected" : ""}>Không dùng FFmpeg</option>
                  <option value="ffmpeg_merge_if_needed" ${ch.download_mode === "ffmpeg_merge_if_needed" ? "selected" : ""}>Ghép FFmpeg khi cần</option>
                </select>
              </div>
            </td>
            <td>${Math.round(ch.polling_interval / 60)} phút</td>
            <td>${websubBadge}</td>
            <td>${apiBadge}</td>
            <td style="font-size: 0.775rem;">${lastDetected}</td>
            <td>
              <label style="display: flex; align-items: center; gap: 0.35rem; cursor: pointer;">
                <input type="checkbox" ${ch.is_active ? "checked" : ""} onchange="app.toggleChannelActive(${ch.id}, this.checked)">
                <span style="font-size: 0.8rem;">${ch.is_active ? "Bật" : "Tắt"}</span>
              </label>
            </td>
            <td>
              <div style="display: flex; gap: 0.4rem;">
                <button class="btn btn-secondary btn-sm" onclick="app.manualPollChannel(${ch.id})" title="Quét bù ngay">Quét</button>
                <button class="btn btn-secondary btn-sm" onclick="app.subscribeWebSub(${ch.id})" title="Đăng ký lại WebSub">WebSub</button>
                <button class="btn btn-secondary btn-sm" onclick="app.deleteChannel(${ch.id}, '${ch.title}')" style="color: var(--danger);" title="Xóa kênh">Xóa</button>
              </div>
            </td>
          </tr>
        `;
      }).join("");

    } catch (e) {
      console.error("Load channels error:", e);
    }
  }

  formatApiError(err, fallback = "Có lỗi xảy ra") {
    if (!err) return fallback;
    const detail = err.detail !== undefined ? err.detail : err;
    if (typeof detail === "string") return detail || fallback;
    if (Array.isArray(detail)) {
      const parts = detail.map((item) => {
        if (typeof item === "string") return item;
        if (item && typeof item === "object") {
          const loc = Array.isArray(item.loc) ? item.loc.filter((x) => x !== "body").join(".") : "";
          const msg = item.msg || item.message || JSON.stringify(item);
          return loc ? `${loc}: ${msg}` : msg;
        }
        return String(item);
      }).filter(Boolean);
      return parts.length ? parts.join("; ") : fallback;
    }
    if (typeof detail === "object") {
      return detail.message || detail.msg || JSON.stringify(detail);
    }
    return String(detail);
  }

  async resolveChannel() {
    const input = document.getElementById("add-channel-url").value.trim();
    if (!input) {
      this.showToast("Vui lòng nhập link kênh hoặc @handle", "warning");
      return;
    }

    const btn = document.getElementById("btn-resolve-channel");
    btn.textContent = "Đang tra cứu...";
    btn.disabled = true;

    try {
      const res = await this.fetchWithAuth("/api/channels/resolve", {
        method: "POST",
        body: JSON.stringify({ url_or_handle: input })
      });

      if (!res.ok) {
        const err = await res.json().catch(() => null);
        throw new Error(this.formatApiError(err, "Không thể xác định kênh YouTube"));
      }

      this.resolvedChannelData = await res.json();

      document.getElementById("preview-avatar").src = this.resolvedChannelData.thumbnail_url || "";
      document.getElementById("preview-title").textContent = this.resolvedChannelData.title;
      document.getElementById("preview-handle").textContent = this.resolvedChannelData.handle || "";
      document.getElementById("preview-channel-id").textContent = this.resolvedChannelData.channel_id;
      document.getElementById("preview-uploads-id").textContent = this.resolvedChannelData.uploads_playlist_id;

      document.getElementById("channel-preview-box").style.display = "block";
      document.getElementById("channel-options-box").style.display = "block";
      this.showToast("Đã tìm thấy kênh YouTube thành công!", "success");

    } catch (e) {
      this.showToast(e.message, "error");
    } finally {
      btn.textContent = "Tra cứu";
      btn.disabled = false;
    }
  }

  onProcessingModeChange() {
    const mode = document.getElementById("channel-processing-mode").value;
    const clipBox = document.getElementById("clip-time-settings");
    clipBox.style.display = (mode === "clip") ? "grid" : "none";
  }

  async confirmAddChannel() {
    if (!this.resolvedChannelData) return;

    const btn = document.getElementById("btn-save-channel");
    if (btn) {
      btn.textContent = "Đang lưu...";
      btn.disabled = true;
    }

    try {
      const rightsEl = document.getElementById("channel-rights-confirmed");
      const rightsConfirmed = rightsEl ? rightsEl.checked : false;
      if (!rightsConfirmed) {
        this.showToast("Bạn bắt buộc phải xác nhận có quyền sở hữu hoặc phân phối nội dung video này.", "warning");
        return;
      }

      const intervalEl = document.getElementById("channel-interval");
      const postingModeEl = document.getElementById("channel-posting-mode");
      const downloadModeEl = document.getElementById("channel-download-mode");
      const procModeEl = document.getElementById("channel-processing-mode");
      const clipStartEl = document.getElementById("channel-clip-start");
      const clipDurEl = document.getElementById("channel-clip-duration");
      const captionTplEl = document.getElementById("channel-caption-template");
      const fastPathEl = document.getElementById("channel-fast-path-enabled");

      const payload = {
        channel_id: this.resolvedChannelData.channel_id,
        handle: this.resolvedChannelData.handle,
        title: this.resolvedChannelData.title,
        description: this.resolvedChannelData.description,
        thumbnail_url: this.resolvedChannelData.thumbnail_url,
        custom_url: this.resolvedChannelData.custom_url,
        uploads_playlist_id: this.resolvedChannelData.uploads_playlist_id,
        rights_confirmed: true,
        polling_interval: intervalEl ? parseInt(intervalEl.value, 10) : 60,
        posting_mode: postingModeEl ? postingModeEl.value : "direct",
        download_mode: downloadModeEl ? downloadModeEl.value : "direct_only",
        video_processing_mode: procModeEl ? procModeEl.value : "original",
        clip_start_seconds: clipStartEl ? parseFloat(clipStartEl.value || "0") : 0,
        clip_duration_seconds: clipDurEl ? parseFloat(clipDurEl.value || "60") : 60,
        caption_template: captionTplEl ? captionTplEl.value.trim() : "",
        fast_path_enabled: fastPathEl ? fastPathEl.checked : true
      };

      const res = await this.fetchWithAuth("/api/channels", {
        method: "POST",
        body: JSON.stringify(payload)
      });

      if (!res.ok) {
        const err = await res.json().catch(() => null);
        throw new Error(this.formatApiError(err, "Không thể lưu kênh"));
      }

      const created = await res.json();
      const rawProfilesEl = document.getElementById("channel-genlogin-profiles");
      const rawProfiles = rawProfilesEl ? rawProfilesEl.value : "";
      let profileLinkWarning = null;
      if (rawProfiles && rawProfiles.trim()) {
        const pids = rawProfiles.split(",").map(p => p.trim()).filter(Boolean);
        if (pids.length > 0) {
          profileLinkWarning = await this.saveChannelGenLoginProfiles(created.id, pids);
        }
      }

      if (profileLinkWarning) {
        this.showToast(`Đã lưu kênh '${created.title}', nhưng liên kết GenLogin profile gặp lỗi: ${profileLinkWarning}`, "warning");
      } else {
        this.showToast(`Đã thêm kênh '${created.title}' vào danh sách theo dõi 24/7!`, "success");
      }
      this.closeModal("modal-add-channel");
      this.resolvedChannelData = null;
      const previewBox = document.getElementById("channel-preview-box");
      if (previewBox) previewBox.style.display = "none";
      const optionsBox = document.getElementById("channel-options-box");
      if (optionsBox) optionsBox.style.display = "none";
      const urlInput = document.getElementById("add-channel-url");
      if (urlInput) urlInput.value = "";
      if (rightsEl) rightsEl.checked = false;
      this.loadChannels();

    } catch (e) {
      this.showToast(e.message || "Không thể lưu kênh", "error");
    } finally {
      if (btn) {
        btn.textContent = "Lưu và Bắt đầu theo dõi";
        btn.disabled = false;
      }
    }
  }

  async saveChannelGenLoginProfiles(channelId, profileIds) {
    try {
      for (const pid of profileIds) {
        const addRes = await this.fetchWithAuth("/api/genlogin/profiles", {
          method: "POST",
          body: JSON.stringify({ profile_id: pid, label: "Profile " + pid })
        });
        if (!addRes.ok) {
          const err = await addRes.json().catch(() => null);
          return this.formatApiError(err, `Không thể thêm profile ${pid}`);
        }
      }
      const linkRes = await this.fetchWithAuth(`/api/genlogin/channels/${channelId}/profiles`, {
        method: "PUT",
        body: JSON.stringify({ profile_ids: profileIds })
      });
      if (!linkRes.ok) {
        const err = await linkRes.json().catch(() => null);
        return this.formatApiError(err, "Không thể gắn profile vào kênh");
      }
      return null;
    } catch (e) {
      console.warn("Save profile links error:", e);
      return e.message || "Lỗi kết nối khi lưu profile";
    }
  }

  async updateChannelDownloadMode(channelId, downloadMode) {
    try {
      const res = await this.fetchWithAuth(`/api/channels/${channelId}`, {
        method: "PUT",
        body: JSON.stringify({ download_mode: downloadMode })
      });
      if (!res.ok) {
        const err = await res.json().catch(() => null);
        throw new Error(this.formatApiError(err, "Không thể cập nhật chế độ tải"));
      }
      this.showToast("Đã cập nhật chế độ tải video cho kênh.", "success");
      this.loadChannels(true);
    } catch (e) {
      this.showToast(e.message || "Lỗi cập nhật chế độ tải", "error");
      this.loadChannels(true);
    }
  }

  async toggleChannelActive(channelId, isActive) {
    try {
      const res = await this.fetchWithAuth(`/api/channels/${channelId}`, {
        method: "PUT",
        body: JSON.stringify({ is_active: isActive })
      });
      if (res.ok) {
        this.showToast(isActive ? "Đã bật theo dõi kênh" : "Đã tạm dừng theo dõi kênh", "success");
      }
    } catch (e) {
      this.showToast("Lỗi cập nhật trạng thái kênh", "error");
    }
  }

  async deleteChannel(channelId, channelTitle) {
    if (!confirm(`Bạn có chắc muốn xóa kênh '${channelTitle}' khỏi danh sách theo dõi?`)) return;

    try {
      const res = await this.fetchWithAuth(`/api/channels/${channelId}`, { method: "DELETE" });
      if (res.ok) {
        this.showToast("Đã xóa kênh thành công", "success");
        this.loadChannels();
      }
    } catch (e) {
      this.showToast("Lỗi khi xóa kênh", "error");
    }
  }

  async manualPollChannel(channelId) {
    this.showToast("Đang quét kiểm tra video mới...", "info");
    try {
      const res = await this.fetchWithAuth(`/api/channels/${channelId}/manual-poll`, { method: "POST" });
      if (res.ok) {
        const data = await res.json();
        this.showToast(data.message, "success");
        this.loadChannels();
      }
    } catch (e) {
      this.showToast("Lỗi khi quét kênh", "error");
    }
  }

  async subscribeWebSub(channelId) {
    this.showToast("Đang gửi yêu cầu đăng ký WebSub...", "info");
    try {
      const res = await this.fetchWithAuth(`/api/channels/${channelId}/subscribe-websub`, { method: "POST" });
      if (res.ok) {
        const data = await res.json();
        this.showToast(data.message, "success");
        this.loadChannels();
      } else {
        const err = await res.json();
        throw new Error(err.detail);
      }
    } catch (e) {
      this.showToast(`Lỗi WebSub: ${e.message}`, "error");
    }
  }

  // -------------------------------------------------------------
  // Videos Tab
  // -------------------------------------------------------------
  async loadVideos(silent = false) {
    try {
      const filterEl = document.getElementById("video-filter-status");
      const status = filterEl ? filterEl.value : "";
      const url = status ? `/api/videos?status=${status}` : "/api/videos";

      const res = await this.fetchWithAuth(url);
      if (!res.ok) return;
      const videos = await res.json();

      const tbody = document.getElementById("videos-table-body");
      if (!videos || videos.length === 0) {
        tbody.innerHTML = `<tr><td colspan="6" style="text-align: center; padding: 3rem; color: var(--text-muted);">Không có video nào trong danh sách.</td></tr>`;
        return;
      }

      tbody.innerHTML = videos.map(v => {
        let statusBadge = "";
        switch (v.status) {
          case "queued": statusBadge = `<span class="badge badge-muted">Hàng chờ</span>`; break;
          case "downloading": statusBadge = `<span class="badge badge-warning">Đang tải...</span>`; break;
          case "downloaded": statusBadge = `<span class="badge badge-primary">Đã tải</span>`; break;
          case "processing": statusBadge = `<span class="badge badge-warning">Đang xử lý</span>`; break;
          case "ready": statusBadge = `<span class="badge badge-primary">Sẵn sàng đăng</span>`; break;
          case "uploading": statusBadge = `<span class="badge badge-warning">Đang upload</span>`; break;
          case "preparing_profile": statusBadge = `<span class="badge badge-warning">Đang mở TikTok</span>`; break;
          case "upload_page_open": statusBadge = `<span class="badge badge-muted">Trang TikTok upload đã mở · chưa chọn file</span>`; break;
          case "file_picker_opened": statusBadge = `<span class="badge badge-warning">Picker video đã mở · chưa chọn file</span>`; break;
          case "composer_empty": statusBadge = `<span class="badge badge-muted">Composer mở · chưa có video</span>`; break;
          case "file_selection_pending": statusBadge = `<span class="badge badge-warning">Đang chọn file · chưa xác minh</span>`; break;
          case "file_selected": statusBadge = `<span class="badge badge-warning">Đã gửi file; chờ TikTok xác nhận upload</span>`; break;
          case "tiktok_processing": statusBadge = `<span class="badge badge-warning">TikTok đang xử lý file</span>`; break;
          case "caption_confirmed": statusBadge = `<span class="badge badge-primary">Caption đã xác nhận nguyên văn</span>`; break;
          case "upload_complete": statusBadge = `<span class="badge badge-primary">TikTok đã xử lý xong file</span>`; break;
          case "ready_to_publish": statusBadge = `<span class="badge badge-primary">Sẵn sàng đăng · chưa bấm</span>`; break;
          case "publish_clicking": statusBadge = `<span class="badge badge-warning">Đang chờ kết quả lần bấm</span>`; break;
          case "sent_pending_verification": statusBadge = `<span class="badge badge-warning">Đã bấm Đăng · chờ xác minh</span>`; break;
          case "published": statusBadge = `<span class="badge badge-success">Đã xác minh công khai</span>`; break;
          case "needs_review": statusBadge = `<span class="badge badge-danger">Cần kiểm tra thủ công</span>`; break;
          case "waiting_profile": statusBadge = `<span class="badge badge-muted">Chờ GenLogin profile</span>`; break;
          case "waiting_login": statusBadge = `<span class="badge badge-warning">Cần kiểm tra profile</span>`; break;
          case "draft": statusBadge = `<span class="badge badge-success">Bản nháp TikTok</span>`; break;
          case "dry_run": statusBadge = `<span class="badge badge-muted">Dry-Run</span>`; break;
          case "failed": statusBadge = `<span class="badge badge-danger">Lỗi</span>`; break;
          case "skipped": statusBadge = `<span class="badge badge-muted">Bỏ qua</span>`; break;
          default: statusBadge = `<span class="badge badge-muted">${v.status}</span>`;
        }

        let sourceBadge = `<span class="badge badge-muted">${v.detection_source}</span>`;
        if (v.detection_source === "websub") sourceBadge = `<span class="badge badge-success">WebSub Webhook</span>`;
        else if (v.detection_source === "api_playlist") sourceBadge = `<span class="badge badge-primary">API Uploads</span>`;
        else if (v.detection_source === "atom_feed") sourceBadge = `<span class="badge badge-warning">Atom Feed</span>`;

        return `
          <tr>
            <td>
              <div style="display: flex; gap: 0.75rem; align-items: center;">
                <img src="${v.thumbnail_url || ''}" style="width: 72px; height: 42px; object-fit: cover; border-radius: 4px; background: #000;">
                <div>
                  <div style="font-weight: 700; max-width: 320px; white-space: pre; overflow: hidden; text-overflow: ellipsis;">${v.title}</div>
                  <div style="font-size: 0.75rem; color: var(--text-muted);">
                    <code>${v.youtube_video_id}</code> | <a href="${v.youtube_url}" target="_blank" style="color: var(--primary); text-decoration: none;">Xem link ↗</a>
                  </div>
                </div>
              </div>
            </td>
            <td><strong>${v.channel_title || ""}</strong></td>
            <td>${sourceBadge}</td>
            <td style="font-size: 0.775rem;">${new Date(v.detected_at).toLocaleString()}</td>
            <td>${statusBadge}</td>
            <td>
              <button class="btn btn-secondary btn-sm" onclick="app.openVideoDetail(${v.id})">Chi tiết</button>
            </td>
          </tr>
        `;
      }).join("");

    } catch (e) {
      console.error("Load videos error:", e);
    }
  }

  async openVideoDetail(videoId) {
    this.activeVideoDetailId = videoId;
    try {
      const res = await this.fetchWithAuth(`/api/videos/${videoId}`);
      if (!res.ok) return;
      const v = await res.json();

      document.getElementById("detail-thumb").src = v.thumbnail_url || "";
      document.getElementById("detail-title").textContent = v.title;
      document.getElementById("detail-title").style.whiteSpace = "pre-wrap";
      document.getElementById("detail-video-id").textContent = v.youtube_video_id;
      document.getElementById("detail-channel-title").textContent = v.channel_title || "";
      document.getElementById("detail-yt-link").href = v.youtube_url;
      const statusContainer = document.getElementById("detail-status-container");
      const videoStatusLabels = {
        detected: "Đã phát hiện", queued: "Đang chờ xử lý", downloading: "Đang tải video",
        downloaded: "Đã tải video", processing: "Đang xử lý video", ready: "Sẵn sàng gửi",
        waiting_profile: "Đang chờ GenLogin profile", waiting_login: "Cần kiểm tra profile",
        uploading: "Đang gửi file", preparing_profile: "Đang mở TikTok",
        upload_page_open: "Trang TikTok upload đã mở · chưa chọn file",
        file_picker_opened: "Picker video đã mở · chưa chọn file", composer_empty: "Composer mở · chưa có video",
        file_selection_pending: "Đang chọn file · chưa xác minh",
        file_selected: "Đã chọn file; chờ TikTok xác nhận đã nhận video",
        tiktok_processing: "TikTok đang xử lý file", caption_confirmed: "Caption đã xác nhận nguyên văn",
        upload_complete: "TikTok đã xử lý xong file", ready_to_publish: "Sẵn sàng đăng · chưa bấm",
        publish_clicking: "Đã ghi nhận ý định bấm · đang chờ xác minh", sent_pending_verification: "Đã bấm Đăng · đang chờ xác minh",
        published: "Đã xác minh bài công khai", needs_review: "Cần kiểm tra thủ công",
        dry_run: "Dry-Run · chưa gửi", failed: "Thất bại", skipped: "Đã bỏ qua"
      };
      if (statusContainer) statusContainer.textContent = `Trạng thái video: ${videoStatusLabels[v.status] || v.status}`;

      document.getElementById("detail-raw-size").textContent = v.raw_file_size ? `${(v.raw_file_size / (1024*1024)).toFixed(1)} MB` : "Chưa tải";
      document.getElementById("detail-proc-size").textContent = v.processed_file_size ? `${(v.processed_file_size / (1024*1024)).toFixed(1)} MB` : "Chưa xử lý";
      document.getElementById("detail-res").textContent = v.width && v.height ? `${v.width}x${v.height}` : "--";
      document.getElementById("detail-duration").textContent = v.duration_seconds ? `${Math.round(v.duration_seconds)}s` : "--";
      document.getElementById("detail-sha256").textContent = v.processed_file_sha256 || v.raw_file_sha256 || "--";

      this.renderDeliveryDetails(v);

      const timelineEl = document.getElementById("detail-timeline");
      if (v.logs && v.logs.length > 0) {
        timelineEl.replaceChildren();
        for (const log of v.logs) {
          const item = document.createElement("div");
          item.className = `timeline-item ${log.status}`;
          const dot = document.createElement("div"); dot.className = "timeline-dot";
          const header = document.createElement("div"); header.className = "timeline-header";
          const step = document.createElement("span"); step.textContent = log.step;
          const time = document.createElement("span"); time.className = "timeline-time";
          time.textContent = new Date(log.created_at).toLocaleString();
          header.append(step, time);
          const body = document.createElement("div"); body.className = "timeline-body";
          body.textContent = /đã chọn file trong tiktok/i.test(log.message || "") &&
              !/chưa (xác nhận|đăng|upload)/i.test(log.message || "")
            ? `${log.message} · Chỉ xác nhận file được chọn; upload hoàn tất và bài đăng chưa được xác nhận.`
            : log.message;
          item.append(dot, header, body);
          if (log.details_json) {
            try {
              const d = JSON.parse(log.details_json);
              const parts = [];
              if (d.youtube_video_id) parts.push(`YouTube ${d.youtube_video_id}`);
              if (d.profile_id) parts.push(`Profile ${d.profile_label || d.profile_id}`);
              if (d.job_id) parts.push(`Job ${d.job_id}`);
              if (d.attempt_id) parts.push(`Attempt ${d.attempt_id}${d.attempt ? ` (${d.attempt}/${d.attempt_max || "?"})` : ""}`);
              if (d.old_status || d.new_status) parts.push(`${d.old_status || "—"} → ${d.new_status || "—"}`);
              if (Number.isFinite(d.seconds_since_websub)) parts.push(`+${d.seconds_since_websub.toFixed(1)}s từ WebSub`);
              if (parts.length) {
                const meta = document.createElement("div");
                meta.style.cssText = "font-size:.72rem;color:var(--text-muted);margin-top:.25rem;word-break:break-word";
                meta.textContent = parts.join(" · ");
                item.append(meta);
              }
            } catch (_) { /* Older log rows may contain non-JSON details. */ }
          }
          timelineEl.append(item);
        }
      } else {
        timelineEl.innerHTML = `<div style="color: var(--text-muted); font-size: 0.8rem;">Chưa có nhật ký ghi nhận.</div>`;
      }

      this.openModal("modal-video-detail");
    } catch (e) {
      this.showToast("Không thể tải chi tiết video", "error");
    }
  }

  renderDeliveryDetails(video) {
    const container = document.getElementById("detail-deliveries");
    if (!container) return;
    container.replaceChildren();
    const title = document.createElement("strong");
    title.textContent = "Trạng thái từng GenLogin profile";
    container.append(title);
    if (!video.deliveries || !video.deliveries.length) {
      const empty = document.createElement("div");
      empty.textContent = "Chưa có profile được gắn; video chưa có job TikTok.";
      container.append(empty);
      return;
    }
    const labels = {
      pending: "Đang chờ", retry: "Đã lên lịch thử lại", preparing_profile: "Đang chuẩn bị profile",
      uploading: "Đang gửi file", preparing_profile: "Đang mở TikTok",
      upload_page_open: "Trang TikTok upload đã mở · chưa chọn file",
      file_picker_opened: "Picker video đã mở · chưa chọn file", composer_empty: "Composer mở · chưa có video",
      file_selection_pending: "Đang chọn file · chưa xác minh",
      file_selected: "Đã chọn file; chờ TikTok xác nhận đã nhận video",
      tiktok_processing: "TikTok đang xử lý file", caption_confirmed: "Caption đã xác nhận nguyên văn",
      upload_complete: "TikTok đã xử lý xong file", ready_to_publish: "Sẵn sàng đăng · chưa bấm",
      publish_clicking: "Đang xác định kết quả lần bấm", sent_pending_verification: "Đã bấm Đăng · chờ xác minh",
      published: "Đã xác minh công khai", manual_review: "Cần kiểm tra thủ công",
      needs_review: "Cần kiểm tra thủ công", needs_login: "Cần kiểm tra profile",
      failed: "Thất bại", skipped: "Đã bỏ qua", dry_run: "Dry-Run · chưa gửi"
    };
    for (const delivery of video.deliveries) {
      const card = document.createElement("div");
      card.style.cssText = "border:1px solid var(--border);border-radius:6px;padding:.5rem;margin-top:.4rem";
      const heading = document.createElement("div");
      heading.style.fontWeight = "700";
      heading.textContent = `${delivery.label || "GenLogin"} (${delivery.profile_id}) · ${labels[delivery.status] || delivery.status}`;
      card.append(heading);
      const attempt = document.createElement("div");
      attempt.style.cssText = "font-size:.72rem;color:var(--text-muted);word-break:break-word";
      attempt.textContent = `Job ${delivery.id} · lần ${delivery.attempt_count || 0}/${delivery.max_attempts || 3}` +
        (delivery.attempt_id ? ` · Attempt ${delivery.attempt_id}` : "");
      card.append(attempt);
      const caption = document.createElement("div");
      caption.style.cssText = "margin-top:.25rem;white-space:pre-wrap;word-break:break-word";
      caption.textContent = `Caption: ${delivery.caption || "(rỗng)"}`;
      card.append(caption);
      if (delivery.error) {
        const error = document.createElement("div"); error.textContent = delivery.error;
        error.style.cssText = "margin-top:.2rem;color:#9f1239;white-space:pre-wrap"; card.append(error);
      }
      if (delivery.status === "sent_pending_verification") {
        const help = document.createElement("div");
        help.textContent = "Bài chưa được đánh dấu thành công. Nhập link video TikTok công khai để xác minh; không gửi lại.";
        help.style.cssText = "margin-top:.25rem"; card.append(help);
        const input = document.createElement("input"); input.type = "url";
        input.id = `verify-url-${delivery.id}`; input.placeholder = "https://www.tiktok.com/@.../video/...";
        input.className = "form-control"; input.style.marginTop = ".3rem";
        input.value = delivery.verification_url || ""; card.append(input);
        const verify = document.createElement("button"); verify.className = "btn btn-secondary btn-sm";
        verify.style.marginTop = ".3rem"; verify.textContent = "Kiểm tra link công khai";
        verify.onclick = () => this.verifyDelivery(video.id, delivery.id); card.append(verify);
      }
      if (["manual_review", "needs_review", "failed", "needs_login"].includes(delivery.status) &&
          !delivery.post_clicked_at && !delivery.publish_intent_at) {
        const canStartFreshUpload = Boolean(
          delivery.file_selection_attempted || delivery.file_injected_at || delivery.composer_conflict
        );
        const retry = document.createElement("button"); retry.className = "btn btn-secondary btn-sm";
        retry.style.marginTop = ".3rem";
        retry.textContent = (delivery.file_selection_attempted || delivery.file_injected_at)
          ? "Kiểm tra composer TikTok hiện tại" : "Thử lại profile";
        retry.onclick = () => this.retryDelivery(video.id, delivery.id, false);
        card.append(retry);
        if (canStartFreshUpload) {
          const restart = document.createElement("button"); restart.className = "btn btn-secondary btn-sm";
          restart.style.marginTop = ".3rem";
          restart.textContent = delivery.composer_conflict && !delivery.file_selection_attempted && !delivery.file_injected_at
            ? "Composer đã trống · gửi video này" : "Tôi đã kiểm tra và dọn composer · chọn file mới";
          restart.title = "Chỉ bấm sau khi đã mở GenLogin, xóa media cũ và xác nhận TikTok composer đang trống.";
          restart.onclick = () => {
            const warning = "Hãy mở profile GenLogin và xác nhận TikTok composer đã trống, không còn video hoặc upload cũ. " +
              "Sau khi xác nhận, ứng dụng sẽ gửi lại file của job này; nếu kênh dùng đăng trực tiếp và đăng thật đang bật, luồng có thể tự bấm Đăng. Tiếp tục?";
            if (window.confirm(warning)) this.retryDelivery(video.id, delivery.id, true);
          };
          card.append(restart);
        }
      }
      container.append(card);
    }
  }

  async verifyDelivery(videoId, deliveryId) {
    const input = document.getElementById(`verify-url-${deliveryId}`);
    const url = input ? input.value.trim() : "";
    try {
      const res = await this.fetchWithAuth(`/api/videos/${videoId}/deliveries/${deliveryId}/verify`, {
        method: "POST", body: JSON.stringify({ verification_url: url })
      });
      const data = await res.json();
      this.showToast(data.message || data.detail || (res.ok ? "Đã xếp xác minh" : "Không thể xếp xác minh"), res.ok ? "info" : "error");
      if (res.ok) this.openVideoDetail(videoId);
    } catch (e) { this.showToast("Không thể gửi link xác minh", "error"); }
  }

  async retryDelivery(videoId, deliveryId, confirmedClear = false) {
    try {
      const res = await this.fetchWithAuth(`/api/videos/${videoId}/deliveries/${deliveryId}/retry`, {
        method: "POST", body: JSON.stringify({ confirmed_clear: confirmedClear })
      });
      const data = await res.json();
      this.showToast(data.message || data.detail || "Không thể thử lại lượt giao", res.ok ? "success" : "error");
      if (res.ok) { this.openVideoDetail(videoId); this.loadVideos(); }
    } catch (e) { this.showToast("Không thể thử lại lượt giao", "error"); }
  }

  async actionRetryVideo() {
    if (!this.activeVideoDetailId) return;
    try {
      const res = await this.fetchWithAuth(`/api/videos/${this.activeVideoDetailId}/retry`, { method: "POST" });
      if (res.ok) {
        this.showToast("Đã đưa video vào hàng chờ thử lại!", "success");
        this.openVideoDetail(this.activeVideoDetailId);
        this.loadVideos();
      }
    } catch (e) {
      this.showToast("Lỗi khi thử lại video", "error");
    }
  }

  async actionSkipVideo() {
    if (!this.activeVideoDetailId) return;
    try {
      const res = await this.fetchWithAuth(`/api/videos/${this.activeVideoDetailId}/skip`, { method: "POST" });
      if (res.ok) {
        this.showToast("Đã đánh dấu bỏ qua video này", "success");
        this.openVideoDetail(this.activeVideoDetailId);
        this.loadVideos();
      }
    } catch (e) {
      this.showToast("Lỗi khi bỏ qua video", "error");
    }
  }

  openManualPostModal() {
    const title = document.getElementById("detail-title").textContent;
    document.getElementById("manual-post-caption").value = title;
    this.openModal("modal-manual-post");
  }

  async submitManualPost() {
    if (!this.activeVideoDetailId) return;
    const caption = document.getElementById("manual-post-caption").value;

    this.showToast("Đang cập nhật luồng gửi cho các profile TikTok...", "info");
    try {
      const res = await this.fetchWithAuth(`/api/videos/${this.activeVideoDetailId}/manual-post`, {
        method: "POST",
        body: JSON.stringify({ custom_caption: caption })
      });
      if (res.ok) {
        const data = await res.json();
        this.showToast(data.message, data.published ? "success" : "info");
        this.closeModal("modal-manual-post");
        this.openVideoDetail(this.activeVideoDetailId);
        this.loadVideos();
      } else {
        const err = await res.json();
        throw new Error(err.detail);
      }
    } catch (e) {
      this.showToast(`Lỗi khi đăng TikTok: ${e.message}`, "error");
    }
  }

  // -------------------------------------------------------------
  // Settings Tab & In-App Updater
  // -------------------------------------------------------------
  async loadSettings() {
    try {
      const res = await this.fetchWithAuth("/api/settings");
      if (!res.ok) return;
      const s = await res.json();

      document.getElementById("setting-dry-run").checked = s.dry_run;
      document.getElementById("setting-storage-dir").value = s.storage_dir;
      document.getElementById("setting-max-storage").value = s.max_storage_gb;
      document.getElementById("setting-retention-policy").value = s.retention_policy;

      const ytHelp = document.getElementById("setting-youtube-key-help");
      if (ytHelp) {
        ytHelp.textContent = s.youtube_api_key_configured
          ? `Đã lưu trong SQLite: ${s.youtube_api_key_masked} (Không cần cấu hình lại trừ khi muốn đổi key mới)`
          : `Chưa cấu hình. (Đang dùng Atom Feed làm dự phòng)`;
      }

      const webhookUrlInput = document.getElementById("setting-webhook-url");
      if (webhookUrlInput) {
        webhookUrlInput.value = s.webhook_base_url || "";
        this.onTunnelUrlInput(s.webhook_base_url || "");
      }

      const telegramTokenHelp = document.getElementById("setting-telegram-token-help");
      if (telegramTokenHelp) {
        telegramTokenHelp.textContent = s.telegram_bot_token_configured
          ? `Đã lưu an toàn: ${s.telegram_bot_token_masked}. Để giữ token hiện tại, để trống ô.`
          : "Chưa cấu hình Bot Token.";
      }
      const telegramChatInput = document.getElementById("setting-telegram-chat-id");
      if (telegramChatInput) telegramChatInput.value = s.telegram_chat_id || "";
      const telegramTokenInput = document.getElementById("setting-telegram-token");
      if (telegramTokenInput) telegramTokenInput.value = "";

      const verBadge = document.getElementById("badge-current-version");
      if (verBadge) verBadge.textContent = `v${s.app_version}`;

    } catch (e) {
      console.error("Load settings error:", e);
    }
  }

  onTunnelUrlInput(val) {
    const previewEl = document.getElementById("setting-callback-url-preview");
    if (!previewEl) return;
    val = (val || "").trim().replace(/\/+$/, "");
    if (!val) {
      previewEl.value = "Chưa cấu hình URL Tunnel";
      return;
    }
    // Clean accidental webhook path suffixes
    if (val.endsWith("/api/webhook/websub")) {
      val = val.substring(0, val.length - "/api/webhook/websub".length).replace(/\/+$/, "");
    }
    previewEl.value = `${val}/api/webhook/websub`;
  }

  copyCallbackUrl() {
    const previewEl = document.getElementById("setting-callback-url-preview");
    if (!previewEl || !previewEl.value || previewEl.value.startsWith("Chưa")) {
      this.showToast("Chưa có URL Callback hoàn chỉnh để sao chép", "warning");
      return;
    }
    navigator.clipboard.writeText(previewEl.value).then(() => {
      this.showToast("Đã sao chép URL Callback vào clipboard!", "success");
    }).catch(() => {
      previewEl.select();
      document.execCommand("copy");
      this.showToast("Đã sao chép URL Callback!", "success");
    });
  }

  toggleApiKeyVisibility(inputId) {
    const input = document.getElementById(inputId);
    if (!input) return;
    input.type = input.type === "password" ? "text" : "password";
  }

  async testTunnelConnection() {
    const rawUrl = document.getElementById("setting-webhook-url").value.trim();
    if (!rawUrl) {
      this.showToast("Vui lòng nhập URL Cloudflare Tunnel trước khi kiểm tra.", "warning");
      return;
    }

    const btn = document.getElementById("btn-test-tunnel");
    const alertBox = document.getElementById("tunnel-test-alert");
    btn.textContent = "Đang kiểm tra kết nối...";
    btn.disabled = true;
    alertBox.style.display = "none";

    try {
      const res = await this.fetchWithAuth("/api/settings/test-tunnel", {
        method: "POST",
        body: JSON.stringify({ url: rawUrl })
      });

      const data = await res.json();
      alertBox.style.display = "block";

      if (data.success) {
        alertBox.style.background = "#f0fdf4";
        alertBox.style.border = "1px solid #86efac";
        alertBox.style.color = "#166534";
        alertBox.innerHTML = `<strong>✓ THÀNH CÔNG:</strong> ${data.message}<br><small style="margin-top:4px;display:block;">URL: <code>${data.callback_url}</code> (Cổng xác minh: 8001)</small>`;
        this.showToast("Kết nối Cloudflare Tunnel thành công!", "success");
      } else {
        alertBox.style.background = "#fef2f2";
        alertBox.style.border = "1px solid #fca5a5";
        alertBox.style.color = "#991b1b";
        alertBox.innerHTML = `<strong>✗ CẢNH BÁO / LỖI:</strong> ${data.message}`;
        this.showToast("Kiểm tra kết nối thất bại.", "error");
      }
    } catch (e) {
      alertBox.style.display = "block";
      alertBox.style.background = "#fef2f2";
      alertBox.style.border = "1px solid #fca5a5";
      alertBox.style.color = "#991b1b";
      alertBox.innerHTML = `<strong>✗ LỖI KẾT NỐI:</strong> ${e.message}`;
      this.showToast("Lỗi kiểm tra URL Tunnel", "error");
    } finally {
      btn.textContent = "⚡ Kiểm tra kết nối";
      btn.disabled = false;
    }
  }

  async resubscribeAllChannels() {
    const btn = document.getElementById("btn-resubscribe-all");
    btn.textContent = "Đang đăng ký lại...";
    btn.disabled = true;

    try {
      const res = await this.fetchWithAuth("/api/settings/resubscribe-all", { method: "POST" });
      if (!res.ok) {
        const err = await res.json();
        throw new Error(err.detail || "Đăng ký lại WebSub thất bại");
      }
      const data = await res.json();
      this.showToast(`Đã gửi yêu cầu đăng ký lại WebSub cho ${data.total} kênh!`, "success");
    } catch (e) {
      this.showToast(e.message, "error");
    } finally {
      btn.textContent = "🔄 Đăng ký lại WebSub cho tất cả kênh";
      btn.disabled = false;
    }
  }

  async saveSettings(e) {
    e.preventDefault();
    const payload = {
      dry_run: document.getElementById("setting-dry-run").checked,
      storage_dir: document.getElementById("setting-storage-dir").value.trim(),
      max_storage_gb: parseFloat(document.getElementById("setting-max-storage").value),
      retention_policy: document.getElementById("setting-retention-policy").value,
      webhook_base_url: document.getElementById("setting-webhook-url").value.trim()
    };

    const ytKey = document.getElementById("setting-youtube-key").value.trim();
    if (ytKey) payload.youtube_api_key = ytKey;
    const telegramToken = document.getElementById("setting-telegram-token")?.value.trim();
    const telegramChatId = document.getElementById("setting-telegram-chat-id")?.value.trim();
    if (telegramToken) payload.telegram_bot_token = telegramToken;
    if (telegramChatId) payload.telegram_chat_id = telegramChatId;

    try {
      const res = await this.fetchWithAuth("/api/settings", {
        method: "PUT",
        body: JSON.stringify(payload)
      });
      if (res.ok) {
        this.showToast("Đã lưu toàn bộ cài đặt vào cơ sở dữ liệu thành công!", "success");
        document.getElementById("setting-youtube-key").value = "";
        const telegramTokenInput = document.getElementById("setting-telegram-token");
        if (telegramTokenInput) telegramTokenInput.value = "";
        this.loadSettings();
      } else {
        const err = await res.json();
        throw new Error(err.detail || "Không thể lưu cài đặt");
      }
    } catch (e) {
      this.showToast(`Lỗi lưu cài đặt: ${e.message}`, "error");
    }
  }

  async testTelegramConnection() {
    const btn = document.getElementById("btn-test-telegram");
    if (!btn) return;
    btn.disabled = true;
    btn.textContent = "Đang gửi tin kiểm tra...";
    try {
      const res = await this.fetchWithAuth("/api/settings/test-telegram", { method: "POST" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Gửi tin kiểm tra thất bại");
      this.showToast(data.message || "Đã gửi tin kiểm tra tới Telegram.", "success");
    } catch (e) {
      this.showToast(e.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "📨 Gửi tin nhắn kiểm tra";
    }
  }

  async checkAppUpdate() {
    const btn = document.getElementById("btn-check-update");
    const statusText = document.getElementById("update-check-status");
    const infoBox = document.getElementById("update-info-box");

    btn.textContent = "Đang kiểm tra GitHub...";
    btn.disabled = true;
    statusText.textContent = "Đang kết nối GitHub Releases...";

    try {
      const res = await this.fetchWithAuth("/api/settings/check-update");
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}`);
      }
      const data = await res.json();
      this.latestUpdateInfo = data;

      statusText.textContent = data.message;

      if (data.has_update) {
        infoBox.style.display = "block";
        document.getElementById("update-release-title").textContent = data.release_name || `Bản phát hành v${data.latest_version}`;
        const sizeMb = data.asset_size ? `${(data.asset_size / (1024*1024)).toFixed(1)} MB` : "Chưa rõ";
        const dateStr = data.published_at ? new Date(data.published_at).toLocaleDateString() : "--";
        document.getElementById("update-meta-info").textContent = `Kích thước: ${sizeMb} | Ngày phát hành: ${dateStr}`;
        document.getElementById("update-release-notes").innerHTML = (data.release_notes || "").replace(/\n/g, "<br>");
        document.getElementById("update-sha256-preview").textContent = data.sha256 || "Sẽ tự tính và kiểm tra khi tải";
        this.showToast("Đã tìm thấy bản cập nhật mới!", "success");
      } else {
        infoBox.style.display = "none";
        this.showToast(data.message, "info");
      }

    } catch (e) {
      statusText.textContent = `Lỗi kiểm tra cập nhật: ${e.message}`;
      this.showToast(`Lỗi kiểm tra cập nhật: ${e.message}`, "error");
    } finally {
      btn.textContent = "🔍 Kiểm tra bản cập nhật";
      btn.disabled = false;
    }
  }

  async applyAppUpdate() {
    if (!this.latestUpdateInfo || !this.latestUpdateInfo.download_url) {
      this.showToast("Không tìm thấy link tải bản cập nhật hợp lệ.", "error");
      return;
    }

    if (!confirm(`Xác nhận cài đặt bản cập nhật v${this.latestUpdateInfo.latest_version}?\n\nỨng dụng sẽ tự động tải, kiểm tra mã SHA-256, sao lưu bản cũ và khởi động lại sau vài giây.`)) {
      return;
    }

    const btn = document.getElementById("btn-apply-update");
    btn.textContent = "Đang tải & xác minh SHA-256...";
    btn.disabled = true;

    try {
      const res = await this.fetchWithAuth("/api/settings/apply-update", {
        method: "POST",
        body: JSON.stringify({
          target_version: this.latestUpdateInfo ? this.latestUpdateInfo.latest_version : null
        })
      });

      if (!res.ok) {
        const err = await res.json();
        throw new Error(err.detail || "Không thể khởi chạy bộ cập nhật");
      }

      const result = await res.json();
      this.showToast("Đang khởi động lại ứng dụng...", "info");
      btn.textContent = "Đã tải xong; ứng dụng đang khởi động lại...";

    } catch (e) {
      this.showToast(`Lỗi cập nhật: ${e.message}`, "error");
      btn.textContent = "⚡ Tải & Cài đặt cập nhật ngay";
      btn.disabled = false;
    }
  }

  // -------------------------------------------------------------
  // GenLogin Helpers
  // -------------------------------------------------------------
  async genLoginErrorFromResponse(res) {
    let payload;
    try {
      payload = await res.json();
    } catch (_e) {
      return `API trả về response không hợp lệ (HTTP ${res.status}).`;
    }
    const detail = payload && payload.detail;
    const code = detail && typeof detail === "object" ? detail.code : "";
    const message = detail && typeof detail === "object" ? detail.message : detail;
    const messages = {
      genlogin_not_running: "GenLogin chưa chạy hoặc Local API không kết nối được.",
      genlogin_timeout: "GenLogin Local API timeout; hãy kiểm tra GenLogin rồi thử lại.",
      genlogin_http_error: "GenLogin Local API trả lỗi HTTP.",
      genlogin_invalid_response: "Response danh sách profile GenLogin sai định dạng.",
      genlogin_route_not_found: "Không tìm thấy route danh sách profile của phiên bản GenLogin này.",
      profile_open_failed: "Không thể mở profile hoặc tab TikTok upload.",
    };
    return `${messages[code] || `Yêu cầu GenLogin thất bại (HTTP ${res.status}).`}${message ? ` ${message}` : ""}`;
  }

  async restoreSavedGenLoginProfiles(select) {
    if (!select) return;
    try {
      const res = await this.fetchWithAuth("/api/genlogin/profiles");
      if (!res.ok) return;
      const savedProfiles = await res.json();
      if (!Array.isArray(savedProfiles)) return;
      const previousValue = select.value;
      const options = Array.from(select.options || select.children || []);
      const existingIds = new Set(options.map(option => option.value).filter(Boolean));
      for (const profile of savedProfiles) {
        if (!profile || typeof profile.profile_id !== "string" || !profile.profile_id.trim() ||
            profile.is_active === false || existingIds.has(profile.profile_id)) continue;
        const option = document.createElement("option");
        option.value = profile.profile_id;
        const name = typeof profile.label === "string" && profile.label.trim() ? profile.label.trim() : profile.profile_id;
        option.textContent = `${name} · ID: ${profile.profile_id} · trạng thái Local API chưa rõ`;
        options.push(option);
        existingIds.add(profile.profile_id);
      }
      select.replaceChildren(...options);
      if (options.some(option => option.value === previousValue)) select.value = previousValue;
    } catch (_e) {
      // Preserve the current dropdown if both the Local API and backend request fail.
    }
  }

  async discoverGenLoginProfiles() {
    const select = document.getElementById("dashboard-genlogin-profile");
    const badge = document.getElementById("tiktok-status-badge");
    const details = document.getElementById("tiktok-account-details");
    const setStatus = (kind, text) => {
      if (badge) {
        badge.className = `badge ${kind}`;
        badge.textContent = text;
      }
      if (details) details.textContent = text;
    };
    if (badge) {
      badge.className = "badge badge-warning";
      badge.textContent = "Đang kiểm tra GenLogin…";
    }
    try {
      const controller = new AbortController();
      const timeoutId = setTimeout(() => controller.abort(), 20000);
      let res;
      try {
        res = await this.fetchWithAuth("/api/genlogin/local-profiles", { signal: controller.signal });
      } finally {
        clearTimeout(timeoutId);
      }
      if (!res.ok) {
        const message = await this.genLoginErrorFromResponse(res);
        const kind = res.status >= 500 ? "badge-danger" : "badge-warning";
        setStatus(kind, message);
        await this.restoreSavedGenLoginProfiles(select);
        return;
      }
      let data;
      try {
        data = await res.json();
      } catch (_e) {
        setStatus("badge-danger", "GenLogin API trả về JSON không hợp lệ; danh sách cũ được giữ nguyên.");
        await this.restoreSavedGenLoginProfiles(select);
        return;
      }
      if (!select) return;
      if (!data || !Array.isArray(data.profiles) || data.profiles.some(profile =>
        !profile || typeof profile !== "object" || typeof profile.profile_id !== "string" || !profile.profile_id.trim())) {
        setStatus("badge-danger", "Response danh sách profile GenLogin sai định dạng; danh sách cũ được giữ nguyên.");
        await this.restoreSavedGenLoginProfiles(select);
        return;
      }

      const profiles = data.profiles;
      const previousValue = select.value;
      const options = [];
      const placeholder = document.createElement("option");
      placeholder.value = "";
      placeholder.textContent = profiles.length ? "Chọn profile GenLogin" : "Local API kết nối · không tìm thấy profile nào";
      options.push(placeholder);
      for (const profile of profiles) {
        const id = profile.profile_id.trim();
        const name = typeof profile.label === "string" && profile.label.trim() ? profile.label.trim() : id;
        const connection = profile.is_running === true ? "đang chạy" :
          profile.is_running === false ? "chưa chạy" : "trạng thái chưa rõ";
        const option = document.createElement("option");
        option.value = id;
        option.textContent = `${name} · ID: ${id} · ${connection}`;
        options.push(option);
      }
      select.replaceChildren(...options);
      if (profiles.some(profile => profile.profile_id.trim() === previousValue)) select.value = previousValue;
      if (profiles.length) {
        setStatus("badge-success", `GenLogin Local API kết nối · ${profiles.length} profile`);
      } else {
        setStatus("badge-warning", "GenLogin Local API kết nối · không tìm thấy profile nào");
      }
    } catch (e) {
      console.warn("Discover profiles error:", e);
      const message = e && e.name === "AbortError"
        ? "Yêu cầu tới backend bị timeout khi tìm profile GenLogin."
        : `Không gọi được backend để tìm profile GenLogin: ${e.message || "lỗi kết nối"}`;
      setStatus("badge-danger", `${message} Danh sách cũ được giữ nguyên.`);
      await this.restoreSavedGenLoginProfiles(select);
    }
  }

  async prepareGenLoginProfile() {
    const select = document.getElementById("dashboard-genlogin-profile");
    if (!select || !select.value) {
      this.showToast("Vui lòng chọn profile GenLogin trước", "warning");
      return;
    }
    this.showToast("Đang kết nối profile và mở tab TikTok upload...", "info");
    try {
      const profileId = encodeURIComponent(select.value);
      const res = await this.fetchWithAuth(`/api/genlogin/profiles/${profileId}/open-upload`, { method: "POST" });
      if (!res.ok) throw new Error(await this.genLoginErrorFromResponse(res));
      const data = await res.json();
      if (!data || data.status !== "ready") {
        throw new Error(data && data.message ? data.message : "Backend chưa xác nhận tab TikTok upload sẵn sàng.");
      }
      this.showToast(data.message || "Đã mở tab TikTok upload thành công!", "success");
    } catch (e) {
      this.showToast(`Lỗi mở tab: ${e.message}`, "error");
    }
  }

  // -------------------------------------------------------------
  // Modals & Toasts
  // -------------------------------------------------------------
  openModal(modalId) {
    const el = document.getElementById(modalId);
    if (el) el.classList.add("active");
  }

  closeModal(modalId) {
    const el = document.getElementById(modalId);
    if (el) el.classList.remove("active");
  }

  showToast(message, type = "info") {
    const container = document.getElementById("toast-container");
    if (!container) return;

    const toast = document.createElement("div");
    toast.className = `toast toast-${type}`;
    toast.textContent = message;
    container.appendChild(toast);

    setTimeout(() => {
      toast.style.opacity = "0";
      toast.style.transition = "opacity 0.3s ease";
      setTimeout(() => toast.remove(), 300);
    }, 4000);
  }
}

const app = new App();
