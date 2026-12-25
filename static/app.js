const state = {
  containers: [],
  images: [],
  volumes: [],
  disk: null,
  mac: null,
  browsePath: null,
  browseParent: null,
  mode: "docker",
  timer: null,
  macLoaded: false,
  macLoading: false,
  pressure: null,
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => [...document.querySelectorAll(sel)];

function toast(msg, isError = false) {
  const el = $("#toast");
  el.hidden = false;
  el.textContent = msg;
  el.classList.toggle("error", isError);
  clearTimeout(toast._t);
  toast._t = setTimeout(() => {
    el.hidden = true;
  }, 4200);
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (!res.ok) {
    const detail = data?.detail || res.statusText || "Request failed";
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return data;
}

function escapeHtml(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function escapeAttr(s) {
  return escapeHtml(s).replaceAll("'", "&#39;");
}

function renderDisk(disk) {
  state.disk = disk;
  $("#disk-total").textContent = disk.total_size_human;
  $("#disk-reclaim").textContent = `Reclaimable ≈ ${disk.total_reclaimable_human}`;
  const max = Math.max(...disk.layers.map((l) => l.size), 1);
  $("#layer-bars").innerHTML = disk.layers
    .map((l) => {
      const pct = Math.max(4, Math.round((l.size / max) * 100));
      const reclaimPct =
        l.size > 0 ? Math.max(0, Math.round((l.reclaimable / l.size) * pct)) : 0;
      return `
        <div class="layer">
          <div class="layer-name">${l.type}</div>
          <div class="bar" title="${l.note || ""}">
            <span style="width:${pct}%">
              <span class="reclaim" style="width:${reclaimPct ? (reclaimPct / pct) * 100 : 0}%;height:100%;display:block"></span>
            </span>
          </div>
          <div class="layer-meta">${l.size_human} · ${l.active}/${l.total} active · free ${l.reclaimable_human}</div>
        </div>`;
    })
    .join("");
}

function portText(ports) {
  if (!ports?.length) return '<span class="muted">—</span>';
  return `<span class="mono">${ports.slice(0, 3).join(", ")}${ports.length > 3 ? "…" : ""}</span>`;
}

function renderContainers() {
  const q = ($("#filter-containers").value || "").toLowerCase();
  const onlyRunning = $("#only-running").checked;
  const rows = state.containers.filter((c) => {
    if (onlyRunning && c.state !== "running") return false;
    if (!q) return true;
    return [c.name, c.image, c.state, ...(c.ports || [])].join(" ").toLowerCase().includes(q);
  });

  $("#tbody-containers").innerHTML = rows
    .map((c) => {
      const health = c.health ? ` · ${c.health}` : "";
      const running = c.state === "running";
      return `<tr>
        <td><div class="name">${escapeHtml(c.name)}</div><div class="mono muted">${c.id}</div></td>
        <td><span class="badge ${c.state}">${c.state}${health}</span></td>
        <td class="mono">${escapeHtml(c.image)}</td>
        <td>${portText(c.ports)}</td>
        <td class="muted">${c.created}</td>
        <td><div class="actions">
          ${
            running
              ? `<button class="btn tiny stop" data-c-action="stop" data-id="${c.id}">Stop</button>
                 <button class="btn tiny" data-c-action="restart" data-id="${c.id}">Restart</button>`
              : `<button class="btn tiny" data-c-action="start" data-id="${c.id}">Start</button>`
          }
          <button class="btn tiny remove" data-c-action="remove" data-id="${c.id}" data-name="${escapeAttr(c.name)}">Remove</button>
        </div></td>
      </tr>`;
    })
    .join("");
}

function renderImages() {
  const q = ($("#filter-images").value || "").toLowerCase();
  const onlyUnused = $("#only-unused-images").checked;
  const rows = state.images.filter((img) => {
    if (onlyUnused && img.containers > 0) return false;
    if (!q) return true;
    return [img.primary_tag, img.id, ...(img.tags || [])].join(" ").toLowerCase().includes(q);
  });

  $("#tbody-images").innerHTML = rows
    .map(
      (img) => `<tr>
      <td><div class="name mono">${escapeHtml(img.primary_tag)}</div><div class="mono muted">${img.id}</div></td>
      <td class="mono">${img.size_human}</td>
      <td>${img.containers ? `${img.containers} container(s)` : '<span class="muted">unused</span>'}</td>
      <td class="muted">${img.created}</td>
      <td><div class="actions">
        <button class="btn tiny remove" data-img-remove="${escapeAttr(img.full_id)}" data-name="${escapeAttr(img.primary_tag)}">Remove</button>
      </div></td>
    </tr>`
    )
    .join("");
}

function renderVolumes() {
  const q = ($("#filter-volumes").value || "").toLowerCase();
  const onlyUnused = $("#only-unused-volumes").checked;
  const rows = state.volumes.filter((v) => {
    if (onlyUnused && v.in_use) return false;
    if (!q) return true;
    return [v.name, ...(v.used_by || [])].join(" ").toLowerCase().includes(q);
  });

  $("#tbody-volumes").innerHTML = rows
    .map(
      (v) => `<tr>
      <td><div class="name mono">${escapeHtml(v.name)}</div></td>
      <td class="mono">${v.size_human}</td>
      <td>${
        v.used_by?.length
          ? `<span class="mono">${escapeHtml(v.used_by.slice(0, 3).join(", "))}${v.used_by.length > 3 ? "…" : ""}</span>`
          : '<span class="muted">unused</span>'
      }</td>
      <td class="muted">${v.created}</td>
      <td><div class="actions">
        ${
          v.in_use
            ? ""
            : `<button class="btn tiny remove" data-vol-remove="${escapeAttr(v.name)}">Remove</button>`
        }
      </div></td>
    </tr>`
    )
    .join("");
}

function sizeRow(item, { labelKey = "display", drill = true } = {}) {
  const label = item.label || item[labelKey] || item.name;
  const canDrill = drill && item.is_dir !== false;
  return `<tr>
    <td><div class="name">${escapeHtml(label)}</div><div class="mono muted">${escapeHtml(item.path || "")}</div></td>
    <td class="mono">${escapeHtml(item.size_human)}</td>
    <td><div class="actions">
      ${canDrill ? `<button class="btn tiny" data-mac-open="${escapeAttr(item.path)}">Open</button>` : ""}
    </div></td>
  </tr>`;
}

function renderMacVolume(volume) {
  if (!volume) return;
  $("#mac-used").textContent = `${volume.used_human} used`;
  $("#mac-free").textContent = `${volume.free_human} free · ${volume.used_percent}% of ${volume.total_human}`;
  const fill = $("#mac-meter-fill");
  fill.style.width = `${Math.min(100, volume.used_percent)}%`;
  fill.classList.toggle("warn", volume.used_percent >= 80 && volume.used_percent < 90);
  fill.classList.toggle("critical", volume.used_percent >= 90);
}

function renderHistoryChart(history) {
  const svg = $("#history-chart");
  const meta = $("#history-meta");
  if (!history?.length) {
    svg.innerHTML = "";
    meta.textContent = "(collecting samples — keep this tab open awhile)";
    return;
  }
  const frees = history.map((h) => h.free || 0);
  const min = Math.min(...frees);
  const max = Math.max(...frees);
  const span = Math.max(max - min, 1);
  const w = 320;
  const ht = 64;
  const pts = frees
    .map((v, i) => {
      const x = history.length === 1 ? 0 : (i / (history.length - 1)) * w;
      const y = ht - 4 - ((v - min) / span) * (ht - 8);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
  svg.innerHTML = `
    <polyline fill="none" stroke="#0d7a6f" stroke-width="2.5" points="${pts}" />
    <circle cx="${pts.split(" ").at(-1)?.split(",")[0] || 0}" cy="${pts.split(" ").at(-1)?.split(",")[1] || 0}" r="3.5" fill="#c45c26" />
  `;
  const first = history[0];
  const last = history[history.length - 1];
  meta.textContent = `(${history.length} samples · ${first.ts_human || "?"} → ${last.ts_human || "?"})`;
}

function renderPressure(pressure) {
  if (!pressure) return;
  state.pressure = pressure;
  $("#pressure-explainer").textContent = pressure.explanation || "";
  renderHistoryChart(pressure.history || []);

  const drops = $("#drop-events");
  if (pressure.drop_events?.length) {
    drops.hidden = false;
    drops.innerHTML =
      `<strong>Sudden free-space drops detected</strong>` +
      pressure.drop_events
        .slice()
        .reverse()
        .map(
          (e) =>
            `<p>${escapeHtml(e.at)}: lost ${escapeHtml(e.lost_human)} ` +
            `(${escapeHtml(e.free_before_human)} → ${escapeHtml(e.free_after_human)})` +
            `${e.swap_used_after ? ` · swap then ${escapeHtml(e.swap_used_after_human)}` : ""}` +
            `${e.docker_on_disk_after ? ` · Docker.raw ${escapeHtml(e.docker_on_disk_after_human)}` : ""}` +
            `${e.snapshots_after ? ` · ${e.snapshots_after} snapshots` : ""}` +
            `</p>`
        )
        .join("");
  } else {
    drops.hidden = false;
    drops.innerHTML =
      `<p>No big free-space drops logged yet. Leave the monitor running — when space suddenly disappears, it will pin whether swap, Docker.raw, or snapshots moved.</p>`;
  }

  $("#suspect-cards").innerHTML = (pressure.suspects || [])
    .map(
      (s) => `<article class="suspect ${escapeAttr(s.severity || "watch")}">
        <div class="suspect-bar" aria-hidden="true"></div>
        <div>
          <h3>${escapeHtml(s.title)}</h3>
          <p class="metric">${escapeHtml(s.metric_human || "")}</p>
          <p class="detail">${escapeHtml(s.detail || "")}</p>
        </div>
      </article>`
    )
    .join("");

  const acct = pressure.accounting || {};
  $("#accounting-note").textContent = acct.note || "";
  const acctRows = [...(acct.rows || [])];
  if (acct.unexplained != null) {
    acctRows.push({
      label: "Still unexplained vs disk used",
      bytes_human: acct.unexplained_human || "—",
      note: `Disk reports ${acct.disk_used_human || "—"} used · accounted ${acct.accounted_human || "—"}`,
      unexplained: true,
    });
  }
  $("#tbody-accounting").innerHTML =
    acctRows
      .map(
        (r) => `<tr class="${r.unexplained ? "unexplained" : ""}">
      <td><div class="name">${escapeHtml(r.label || "")}</div></td>
      <td class="mono">${escapeHtml(r.bytes_human || "—")}</td>
      <td class="muted">${escapeHtml(r.note || "")}</td>
    </tr>`
      )
      .join("") ||
    `<tr><td colspan="3" class="muted">No accounting data yet</td></tr>`;

  const swap = pressure.swap || {};
  const swapBits = [
    swap.vm_volume_human ? `VM volume ${swap.vm_volume_human}` : null,
    swap.swap_used_human ? `swap ${swap.swap_used_human}` : null,
    swap.sleepimage_human && swap.sleepimage
      ? `sleepimage ${swap.sleepimage_human}`
      : null,
    swap.vm_volume_path ? `path ${swap.vm_volume_path}` : null,
  ].filter(Boolean);
  $("#swap-summary").textContent =
    (swap.note ? swap.note + " " : "") +
    (swapBits.length ? swapBits.join(" · ") : "No swap/VM data yet.");
  const files = swap.swap_files || [];
  const extra = [];
  if (swap.sleepimage) {
    extra.push({
      name: "sleepimage",
      size_human: swap.sleepimage_human,
    });
  }
  const allFiles = [...files, ...extra];
  $("#tbody-swap-files").innerHTML =
    allFiles
      .map(
        (f) => `<tr>
      <td><div class="name">${escapeHtml(f.name || "")}</div>
        <div class="mono muted">${escapeHtml(f.path || "")}</div></td>
      <td class="mono">${escapeHtml(f.size_human || "—")}</td>
    </tr>`
      )
      .join("") ||
    `<tr><td colspan="2" class="muted">${
      swap.limited_in_docker
        ? "VM volume not visible inside the container — rebuild disk-monitor to mount /System/Volumes/VM."
        : "No swapfiles on disk right now (good — reboot or idle often clears them)."
    }</td></tr>`;
}

function renderMac() {
  const mac = state.mac;
  if (!mac) return;
  renderMacVolume(mac.volume);
  $("#mac-scanned").textContent = `Scanned ${mac.scanned_at}${mac.cached ? " (cached)" : ""}${
    mac.elapsed_seconds != null ? ` · ${mac.elapsed_seconds}s` : ""
  }`;

  const alerts = $("#mac-alerts");
  if (mac.alerts?.length) {
    alerts.hidden = false;
    alerts.innerHTML = mac.alerts.map((a) => `<p>${escapeHtml(a)}</p>`).join("");
  } else {
    alerts.hidden = true;
    alerts.innerHTML = "";
  }

  $("#tbody-hotspots").innerHTML =
    (mac.hotspots || []).map((h) => sizeRow(h)).join("") ||
    `<tr><td colspan="3" class="muted">No hotspot data</td></tr>`;
  $("#tbody-home").innerHTML =
    (mac.home_children || []).map((h) => sizeRow(h)).join("") ||
    `<tr><td colspan="3" class="muted">No home folder data</td></tr>`;

  if (!state.browsePath && mac.home) {
    state.browsePath = mac.home;
    state.browseParent = null;
    $("#mac-browse-path").textContent = "~";
    $("#btn-mac-up").disabled = true;
    $("#tbody-browse").innerHTML =
      (mac.home_children || []).map((c) => sizeRow(c, { labelKey: "name" })).join("") ||
      `<tr><td colspan="3" class="muted">Empty or unreadable</td></tr>`;
  }
}

async function loadPressure() {
  try {
    const pressure = await api("/api/mac/pressure?record=true");
    renderPressure(pressure);
    if (pressure.volume) renderMacVolume(pressure.volume);
    try {
      const w = await api("/api/mac/watcher");
      $("#watcher-status").textContent =
        `Notify watch: ${w.running ? "running" : "stopped"} · every ${w.poll_seconds}s` +
        `${w.last_run ? ` · last check ${w.last_run}` : ""} · ntfy.sh/Mac-ServerMonitor` +
        ` · alerts if free <40GB / <15% or lose ≥10GB in ~15m`;
    } catch {
      /* ignore */
    }
  } catch (err) {
    console.error("pressure failed", err);
  }
}

async function loadMac(force = false) {
  if (state.macLoading) return;
  state.macLoading = true;
  $("#mac-scanned").textContent = "Loading free space…";
  $("#tbody-hotspots").innerHTML =
    `<tr><td colspan="3" class="muted">Scanning folders…</td></tr>`;
  $("#tbody-home").innerHTML =
    `<tr><td colspan="3" class="muted">Scanning home…</td></tr>`;

  try {
    const quick = await api("/api/mac/volume");
    renderMacVolume(quick.volume);
    if (quick.pressure) renderPressure(quick.pressure);
    $("#mac-scanned").textContent = "Scanning folders (up to ~30s)…";

    const mac = await api(`/api/mac/disk?force=${force ? "true" : "false"}`);
    state.mac = mac;
    state.macLoaded = true;
    renderMac();
  } catch (err) {
    console.error("loadMac failed", err);
    $("#mac-scanned").textContent = err.message;
    toast(err.message, true);
  } finally {
    state.macLoading = false;
  }
}

function renderBrowse(data) {
  state.browsePath = data.path;
  const home = state.mac?.home;
  let parent = null;
  if (home && data.path !== home) {
    const parts = data.path.replace(/\/$/, "").split("/");
    parts.pop();
    parent = parts.join("/") || "/";
    if (home.startsWith(parent) && parent.length < home.length) {
      // don't browse above home via Up
      parent = home;
    }
  }
  state.browseParent = parent && parent !== data.path ? parent : null;
  if (home && data.path === home) state.browseParent = null;
  $("#mac-browse-path").textContent = data.display || data.path;
  $("#btn-mac-up").disabled = !state.browseParent;
  $("#tbody-browse").innerHTML =
    (data.children || []).map((c) => sizeRow(c, { labelKey: "name" })).join("") ||
    `<tr><td colspan="3" class="muted">Empty or unreadable</td></tr>`;
}

async function openMacPath(path, force = false) {
  $("#mac-browse-path").textContent = "Scanning…";
  try {
    const data = await api(
      `/api/mac/scan?path=${encodeURIComponent(path)}&force=${force ? "true" : "false"}`
    );
    renderBrowse(data);
  } catch (err) {
    toast(err.message, true);
  }
}

async function refreshDocker() {
  const [status, disk, containers, images, volumes] = await Promise.all([
    api("/api/status"),
    api("/api/disk"),
    api("/api/containers"),
    api("/api/images"),
    api("/api/volumes"),
  ]);

  const el = $("#conn-status");
  if (status.ok) {
    el.textContent = `Docker ${status.server_version} · ${status.cpus} CPUs · ${status.memory}`;
    el.className = "sub ok";
  } else {
    el.textContent = status.error || "Docker unavailable";
    el.className = "sub bad";
  }

  state.containers = containers;
  state.images = images;
  state.volumes = volumes;
  renderDisk(disk);
  renderContainers();
  renderImages();
  renderVolumes();
}

async function refreshAll() {
  try {
    if (state.mode === "mac") {
      // On Mac tab, prioritize pressure sampling over full folder rescans
      await loadPressure();
      if (!state.macLoaded) await loadMac(false);
      try {
        const status = await api("/api/status");
        const el = $("#conn-status");
        if (status.ok) {
          el.textContent = `Docker ${status.server_version} · Mac disk view`;
          el.className = "sub ok";
        }
      } catch {
        /* ignore */
      }
    } else {
      await refreshDocker();
      // Still sample free space quietly while on Docker tab
      try {
        await api("/api/mac/volume");
      } catch {
        /* ignore */
      }
    }
  } catch (err) {
    $("#conn-status").textContent = err.message;
    $("#conn-status").className = "sub bad";
    toast(err.message, true);
  }
}

function setupTabs() {
  $$(".mode-tabs .tab").forEach((tab) => {
    tab.addEventListener("click", async () => {
      $$(".mode-tabs .tab").forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      state.mode = tab.dataset.mode;
      $("#view-docker").classList.toggle("active", state.mode === "docker");
      $("#view-mac").classList.toggle("active", state.mode === "mac");
      if (state.mode === "mac" && !state.macLoaded) {
        await loadMac(false);
      }
    });
  });

  $$("#view-docker .tabs .tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      $$("#view-docker .tabs .tab").forEach((t) => t.classList.remove("active"));
      $$("#view-docker .panel").forEach((p) => p.classList.remove("active"));
      tab.classList.add("active");
      $(`#panel-${tab.dataset.tab}`).classList.add("active");
    });
  });
}

function setupFilters() {
  ["filter-containers", "only-running"].forEach((id) =>
    $(`#${id}`).addEventListener("input", renderContainers)
  );
  ["filter-images", "only-unused-images"].forEach((id) =>
    $(`#${id}`).addEventListener("input", renderImages)
  );
  ["filter-volumes", "only-unused-volumes"].forEach((id) =>
    $(`#${id}`).addEventListener("input", renderVolumes)
  );
}

function setupActions() {
  $("#btn-refresh").addEventListener("click", async () => {
    if (state.mode === "mac") await loadMac(true);
    else await refreshAll();
  });

  $("#btn-mac-rescan").addEventListener("click", () => loadMac(true));
  $("#btn-thin-snapshots").addEventListener("click", async () => {
    if (
      !confirm(
        "Ask macOS to thin/purge local Time Machine snapshots? This is a common fix when space vanishes until reboot."
      )
    ) {
      return;
    }
    try {
      const res = await api("/api/mac/thin-snapshots", { method: "POST" });
      if (res.ok) {
        toast(`Snapshots remaining: ${res.snapshots_remaining}`);
      } else {
        toast(res.error || res.stderr || "Thin failed", true);
      }
      await loadPressure();
    } catch (err) {
      toast(err.message, true);
    }
  });
  $("#btn-ntfy-test").addEventListener("click", async () => {
    try {
      await api("/api/mac/notify-test", { method: "POST" });
      toast("Test alert sent to ntfy.sh/Mac-ServerMonitor");
    } catch (err) {
      toast(err.message, true);
    }
  });
  $("#btn-mac-up").addEventListener("click", () => {
    if (state.browseParent) openMacPath(state.browseParent);
  });

  document.body.addEventListener("click", async (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;

    if (btn.dataset.macOpen) {
      await openMacPath(btn.dataset.macOpen);
      return;
    }

    if (btn.dataset.prune) {
      const target = btn.dataset.prune;
      const labels = {
        containers: "stopped containers",
        images: "unused images",
        volumes: "unused volumes",
        build_cache: "build cache",
        system: "stopped containers, dangling images, unused networks, and build cache (not volumes)",
      };
      if (!confirm(`Prune ${labels[target] || target}?`)) return;
      btn.disabled = true;
      try {
        const res = await api(`/api/prune/${target}`, { method: "POST" });
        toast(`Freed ${res.space_reclaimed_human}`);
        await refreshAll();
      } catch (err) {
        toast(err.message, true);
      } finally {
        btn.disabled = false;
      }
      return;
    }

    if (btn.dataset.cAction) {
      const action = btn.dataset.cAction;
      const id = btn.dataset.id;
      if (action === "remove" && !confirm(`Remove container "${btn.dataset.name}"?`)) return;
      btn.disabled = true;
      try {
        await api(`/api/containers/${id}/${action}`, { method: "POST" });
        toast(`${action} ok`);
        await refreshAll();
      } catch (err) {
        toast(err.message, true);
      } finally {
        btn.disabled = false;
      }
      return;
    }

    if (btn.dataset.imgRemove) {
      if (!confirm(`Remove image "${btn.dataset.name}"?`)) return;
      btn.disabled = true;
      try {
        await api(`/api/images/${encodeURIComponent(btn.dataset.imgRemove)}`, {
          method: "DELETE",
        });
        toast("Image removed");
        await refreshAll();
      } catch (err) {
        toast(err.message, true);
      } finally {
        btn.disabled = false;
      }
      return;
    }

    if (btn.dataset.volRemove) {
      if (!confirm(`Remove volume "${btn.dataset.volRemove}"?`)) return;
      btn.disabled = true;
      try {
        await api(`/api/volumes/${encodeURIComponent(btn.dataset.volRemove)}`, {
          method: "DELETE",
        });
        toast("Volume removed");
        await refreshAll();
      } catch (err) {
        toast(err.message, true);
      } finally {
        btn.disabled = false;
      }
    }
  });

  $("#auto-refresh").addEventListener("change", scheduleRefresh);
}

function scheduleRefresh() {
  clearInterval(state.timer);
  if ($("#auto-refresh").checked) {
    // Mac scans are heavier — refresh less often in that mode
    state.timer = setInterval(refreshAll, state.mode === "mac" ? 60000 : 8000);
  }
}

setupTabs();
$$(".mode-tabs .tab").forEach((tab) => {
  tab.addEventListener("click", () => scheduleRefresh());
});
setupFilters();
setupActions();
(function wireCentralBack() {
  const a = document.getElementById("central-back");
  if (!a) return;
  const host = window.location.hostname || "127.0.0.1";
  const proto = window.location.protocol === "https:" ? "https:" : "http:";
  a.href = `${proto}//${host}:8792/`;
})();
refreshAll();
scheduleRefresh();
