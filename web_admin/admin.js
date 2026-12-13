/** MatchBox Web Admin UI */

// --- API Client ---
function getRelayPrefix() {
    // Detect relay-proxied access: URL ends with /{instance_id}/admin[/]
    // e.g. /FTC/MatchBox/uswacmp/admin -> "/FTC/MatchBox/uswacmp"
    const pathParts = window.location.pathname.split('/').filter(Boolean);
    const adminIdx = pathParts.lastIndexOf('admin');
    if (adminIdx >= 1) {
        return '/' + pathParts.slice(0, adminIdx).join('/');
    }
    return null;
}

function getApiBase() {
    const prefix = getRelayPrefix();
    if (prefix) return prefix + '/api/';
    return '/api/';
}

const API = {
    async get(path) {
        const res = await fetch(getApiBase() + path);
        return res.json();
    },
    async post(path, body) {
        const res = await fetch(getApiBase() + path, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: body ? JSON.stringify(body) : undefined,
        });
        return res.json();
    }
};

// --- State ---
let wsStatus = null;
let wsLogs = null;
let currentStatus = {};
// Settings sync: the status carries config_version, bumped whenever the settings change (here,
// in another browser or in the desktop GUI). The form reloads then, unless it has unsaved edits.
let configVersion = null;
let configDirty = false;
let autoScroll = true;

// --- Tab switching ---
let obsFrameLoaded = false;

function switchTab(tabId) {
    document.querySelectorAll('.tab-btn').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.tab === tabId);
    });
    document.querySelectorAll('.tab-content').forEach(el => {
        el.classList.toggle('active', el.id === 'tab-' + tabId);
    });

    if (tabId === 'scoring') pollScoringEvents();
    if (tabId === 'music') loadMusic();

    // Lazy-load obs-web on first visit to OBS tab
    if (tabId === 'obs' && !obsFrameLoaded) {
        obsFrameLoaded = true;
        const wsBase = getWsBase();
        const password = getVal('cfg-obs-password') || '';
        const prefix = getRelayPrefix();
        const obsWebPath = prefix ? `${prefix}/obs-web/` : '/obs-web/';
        const obsUrl = `${obsWebPath}#${wsBase}/ws/obs` + (password ? `#${password}` : '');

        const frame = document.getElementById('obs-frame');
        if (frame) frame.src = obsUrl;
    }
}

document.addEventListener('DOMContentLoaded', () => {
    // Tab buttons
    document.querySelectorAll('.tab-btn').forEach(btn => {
        btn.addEventListener('click', () => switchTab(btn.dataset.tab));
    });

    // Edits to the settings form: don't overwrite them when the settings change elsewhere
    const markDirty = (e) => { if (e.target && e.target.id && e.target.id.startsWith('cfg-')) configDirty = true; };
    document.addEventListener('input', markDirty);
    document.addEventListener('change', markDirty);

    // Load initial data
    loadConfig();
    loadClips();
    loadStatus();
    loadPhotos();

    // Connect WebSockets
    connectStatusWS();
    connectLogsWS();

    // Button handlers
    document.getElementById('btn-start').addEventListener('click', startMatchbox);
    document.getElementById('btn-stop').addEventListener('click', stopMatchbox);
    document.getElementById('btn-configure-obs').addEventListener('click', configureObs);
    document.getElementById('btn-save-config').addEventListener('click', saveConfig);
    document.getElementById('btn-start-sync').addEventListener('click', startSync);
    document.getElementById('btn-stop-sync').addEventListener('click', stopSync);
    document.getElementById('btn-start-tunnel').addEventListener('click', startTunnel);
    document.getElementById('btn-stop-tunnel').addEventListener('click', stopTunnel);
    document.getElementById('btn-photos-reprocess').addEventListener('click', reprocessPhotos);
    document.getElementById('btn-photos-download').addEventListener('click', downloadPhotoModel);
    document.getElementById('btn-admin-password-remove').addEventListener('click', removeAdminPassword);
    document.getElementById('btn-blank-test-login').addEventListener('click', () => blankAction('blank/test-login', 'Logged in to the scoring system.'));
    document.getElementById('btn-blank-now').addEventListener('click', () => blankAction('blank', 'Sent.'));
    initScoringEvents();
    initMusic();
    initRuleEditors();

    // Open a tab from the address, e.g. /admin/#scoring
    const hashTab = location.hash.slice(1);
    if (hashTab && document.getElementById('tab-' + hashTab)) switchTab(hashTab);

    // Auto-scroll toggle
    const logContainer = document.getElementById('log-container');
    logContainer.addEventListener('scroll', () => {
        const atBottom = logContainer.scrollHeight - logContainer.scrollTop - logContainer.clientHeight < 50;
        autoScroll = atBottom;
    });

    // Periodic refresh
    setInterval(loadClips, 30000);
    setInterval(loadStatus, 10000);
    setInterval(loadPhotos, 15000);
    setInterval(() => {
        if (document.getElementById('tab-music').classList.contains('active')) loadMusic();
    }, 3000);
});

// --- WebSocket connections ---
function getWsBase() {
    const loc = window.location;
    const prefix = getRelayPrefix();

    if (prefix) {
        // Accessed via relay - WS routes through relay at same origin
        const wsProto = loc.protocol === 'https:' ? 'wss:' : 'ws:';
        return `${wsProto}//${loc.host}${prefix}`;
    }

    // Direct access - WS server is on port+1
    const wsPort = parseInt(loc.port || (loc.protocol === 'https:' ? '443' : '80')) + 1;
    return `ws://${loc.hostname}:${wsPort}`;
}

function connectStatusWS() {
    if (wsStatus) { try { wsStatus.close(); } catch(e) {} }

    wsStatus = new WebSocket(getWsBase() + '/ws/status');
    wsStatus.onmessage = (e) => {
        try {
            currentStatus = JSON.parse(e.data);
            updateStatusUI(currentStatus);
        } catch(err) {}
    };
    wsStatus.onclose = () => { setTimeout(connectStatusWS, 3000); };
    wsStatus.onerror = () => {};
}

function connectLogsWS() {
    if (wsLogs) { try { wsLogs.close(); } catch(e) {} }

    wsLogs = new WebSocket(getWsBase() + '/ws/logs');
    wsLogs.onmessage = (e) => {
        try {
            const entry = JSON.parse(e.data);
            appendLog(entry);
        } catch(err) {}
    };
    wsLogs.onclose = () => { setTimeout(connectLogsWS, 3000); };
    wsLogs.onerror = () => {};
}

// --- Status UI ---
function updateStatusUI(status) {
    // Status dots
    setDot('dot-running', status.running);
    setDot('dot-obs', status.obs_connected, status.obs_enabled === false);
    setDot('dot-ftc', status.ftc_connected, status.scoring_enabled === false);
    setDot('dot-tunnel', status.tunnel_connected);

    // Overview cards
    setText('status-running', status.running ? 'Running' : 'Stopped');
    setText('status-field', status.current_field != null ? 'Field ' + status.current_field : '--');
    setText('status-clips', status.clips_count != null ? status.clips_count : '--');
    setText('status-event', status.event_code || '--');
    onConfigVersion(status.config_version);
    if (status.music) renderMusicStatus(status.music);

    // Start/Stop button states
    const startBtn = document.getElementById('btn-start');
    const stopBtn = document.getElementById('btn-stop');
    if (startBtn) startBtn.disabled = !!status.running;
    if (stopBtn) stopBtn.disabled = !status.running;

    // Sync button states
    const startSyncBtn = document.getElementById('btn-start-sync');
    const stopSyncBtn = document.getElementById('btn-stop-sync');
    if (startSyncBtn) startSyncBtn.disabled = !!status.sync_running;
    if (stopSyncBtn) stopSyncBtn.disabled = !status.sync_running;

    // Tunnel button states
    const startTunnelBtn = document.getElementById('btn-start-tunnel');
    const stopTunnelBtn = document.getElementById('btn-stop-tunnel');
    if (startTunnelBtn) startTunnelBtn.disabled = !!status.tunnel_connected;
    if (stopTunnelBtn) stopTunnelBtn.disabled = !status.tunnel_connected;
}

function setDot(id, on, turnedOff) {
    const el = document.getElementById(id);
    if (!el) return;
    el.classList.toggle('on', !!on);
    el.classList.toggle('off', !!turnedOff && !on);  // connection turned off in the settings: grey, not red
    el.title = turnedOff ? 'Turned off in the Connection settings' : '';
}

function setText(id, text) {
    const el = document.getElementById(id);
    if (el) el.textContent = text;
}

// --- Load data ---
async function loadStatus() {
    try {
        const status = await API.get('status');
        currentStatus = status;
        updateStatusUI(status);
    } catch(e) {}
}

async function loadConfig() {
    try {
        const cfg = await API.get('config');
        populateConfigForm(cfg);
        configDirty = false;
    } catch(e) {}
}

// Send settings to MatchBox (which applies them and tells the GUI and other browsers)
async function postConfig(cfg) {
    const result = await API.post('config', cfg);
    configDirty = false;  // what the form shows is now what MatchBox has
    return result;
}

// The settings changed somewhere: show them, and the clips of the (maybe new) event
function onConfigVersion(version) {
    if (version == null || version === configVersion) return;
    const first = configVersion === null;
    configVersion = version;
    if (first) return;  // the page's first status: loaded at start-up already
    if (!configDirty) loadConfig();
    loadClips();
}

async function loadClips() {
    try {
        const clips = await API.get('clips');
        const list = document.getElementById('clips-list');
        if (!list) return;

        if (clips.length === 0) {
            list.innerHTML = '<p style="color: var(--text-muted)">No match clips available yet...</p>';
            return;
        }

        list.innerHTML = clips.map(c => {
            const sizeMB = (c.size / (1024 * 1024)).toFixed(1);
            return `<div class="clip-item">
                <a href="/${c.name}" target="_blank">${c.name}</a>
                <span class="clip-size">${sizeMB} MB</span>
            </div>`;
        }).join('');
    } catch(e) {}
}

// --- Config form ---
function populateConfigForm(cfg) {
    setVal('cfg-event-code', cfg.event_code);
    setChecked('cfg-scoring-enabled', cfg.scoring_enabled !== false);
    setChecked('cfg-obs-enabled', cfg.obs_enabled !== false);
    setVal('cfg-scoring-host', cfg.scoring_host);
    setVal('cfg-scoring-port', cfg.scoring_port);
    setVal('cfg-obs-host', cfg.obs_host);
    setVal('cfg-obs-port', cfg.obs_port);
    setVal('cfg-obs-password', cfg.obs_password);
    setVal('cfg-output-dir', cfg.output_dir);
    setVal('cfg-mdns-name', cfg.mdns_name);
    setVal('cfg-web-port', cfg.web_port);
    setVal('cfg-pre-buffer', cfg.pre_match_buffer_seconds);
    setVal('cfg-post-buffer', cfg.post_match_buffer_seconds);
    setVal('cfg-match-duration', cfg.match_duration_seconds);

    // Scene mappings
    const fsm = cfg.field_scene_mapping || {};
    setVal('cfg-scene-1', fsm['1'] || fsm[1] || '');
    setVal('cfg-scene-2', fsm['2'] || fsm[2] || '');
    setVal('cfg-scene-3', fsm['3'] || fsm[3] || '');

    // Rsync
    setVal('cfg-rsync-host', cfg.rsync_host);
    setVal('cfg-rsync-module', cfg.rsync_module);
    setVal('cfg-rsync-username', cfg.rsync_username);
    setVal('cfg-rsync-password', cfg.rsync_password);
    setVal('cfg-rsync-interval', cfg.rsync_interval_seconds);

    // Tunnel
    setVal('cfg-tunnel-relay-url', cfg.tunnel_relay_url);
    setVal('cfg-tunnel-password', cfg.tunnel_password);
    const allowAdmin = document.getElementById('cfg-tunnel-allow-admin');
    if (allowAdmin) allowAdmin.checked = cfg.tunnel_allow_admin !== false;
    renderAdminPassword(cfg);

    // Field screen blanking
    setChecked('cfg-blank-enabled', cfg.blank_enabled === true);
    setVal('cfg-scoring-username', cfg.scoring_username);
    setVal('cfg-scoring-password', cfg.scoring_password);
    setVal('cfg-blank-commands', cfg.blank_commands);
    setVal('cfg-blank-delay', cfg.blank_delay_seconds);
    setChecked('cfg-blank-on-abort', cfg.blank_on_abort !== false);

    // Companion
    setChecked('cfg-companion-enabled', cfg.companion_enabled === true);
    setVal('cfg-companion-host', cfg.companion_host);
    setVal('cfg-companion-port', cfg.companion_port);
    setChecked('cfg-companion-variables', cfg.companion_set_variables !== false);
    setVal('cfg-companion-mappings', cfg.companion_mappings);

    // Music
    setChecked('cfg-music-enabled', cfg.music_enabled === true);
    setChecked('cfg-music-shuffle', cfg.music_shuffle !== false);
    setVal('cfg-music-fade', cfg.music_fade_seconds);
    setMusicDevice(cfg.music_output_device || '');
    setVal('cfg-music-pin', cfg.music_pin);
    setVal('cfg-music-playlists', cfg.music_playlists);
    setVal('cfg-music-rules', cfg.music_rules);
    if (typeof loadRuleEditors === 'function') loadRuleEditors();
    if (typeof cfg.music_volume === 'number') showMusicVolume(cfg.music_volume);
    updateMusicUrls();

    // Robot photos
    setChecked('cfg-photos-enabled', cfg.robot_photos_enabled !== false);
    setChecked('cfg-photo-colors', cfg.robot_photo_alliance_colors === true);
    setVal('cfg-photo-width', cfg.robot_photo_width);
    setVal('cfg-photo-height', cfg.robot_photo_height);
    setVal('cfg-photo-model', cfg.robot_photo_model === 'u2net' ? 'u2net' : 'birefnet-512');
    setVal('cfg-photo-pin', cfg.robot_photo_pin);
    setVal('cfg-photo-teams', cfg.robot_photo_teams);
    updatePhotosUrl();
}

function getConfigFromForm() {
    return {
        event_code: getVal('cfg-event-code'),
        scoring_enabled: getChecked('cfg-scoring-enabled', true),
        obs_enabled: getChecked('cfg-obs-enabled', true),
        scoring_host: getVal('cfg-scoring-host'),
        scoring_port: parseInt(getVal('cfg-scoring-port')) || 80,
        obs_host: getVal('cfg-obs-host'),
        obs_port: parseInt(getVal('cfg-obs-port')) || 4455,
        obs_password: getVal('cfg-obs-password'),
        output_dir: getVal('cfg-output-dir'),
        mdns_name: getVal('cfg-mdns-name'),
        web_port: parseInt(getVal('cfg-web-port')) || 80,
        pre_match_buffer_seconds: parseInt(getVal('cfg-pre-buffer')) || 10,
        post_match_buffer_seconds: parseInt(getVal('cfg-post-buffer')) || 10,
        match_duration_seconds: parseInt(getVal('cfg-match-duration')) || 158,
        field_scene_mapping: {
            1: getVal('cfg-scene-1'),
            2: getVal('cfg-scene-2'),
            3: getVal('cfg-scene-3'),
        },
        rsync_host: getVal('cfg-rsync-host'),
        rsync_module: getVal('cfg-rsync-module'),
        rsync_username: getVal('cfg-rsync-username'),
        rsync_password: getVal('cfg-rsync-password'),
        rsync_interval_seconds: parseInt(getVal('cfg-rsync-interval')) || 60,
        tunnel_relay_url: getVal('cfg-tunnel-relay-url'),
        tunnel_password: getVal('cfg-tunnel-password'),
        tunnel_allow_admin: document.getElementById('cfg-tunnel-allow-admin')?.checked ?? true,
        blank_enabled: getChecked('cfg-blank-enabled', false),
        scoring_username: getVal('cfg-scoring-username').trim(),
        scoring_password: getVal('cfg-scoring-password'),
        blank_commands: getVal('cfg-blank-commands').trim() || 'blank',
        blank_delay_seconds: (v => isNaN(v) ? 0.25 : Math.max(0, v))(parseFloat(getVal('cfg-blank-delay'))),
        blank_on_abort: getChecked('cfg-blank-on-abort', true),
        companion_enabled: getChecked('cfg-companion-enabled', false),
        companion_host: getVal('cfg-companion-host').trim() || '127.0.0.1',
        companion_port: parseInt(getVal('cfg-companion-port')) || 8000,
        companion_set_variables: getChecked('cfg-companion-variables', true),
        companion_mappings: getVal('cfg-companion-mappings'),
        music_enabled: getChecked('cfg-music-enabled', false),
        music_shuffle: getChecked('cfg-music-shuffle', true),
        music_fade_seconds: Math.max(0, parseFloat(getVal('cfg-music-fade'))) || 0,
        music_output_device: getVal('cfg-music-device'),
        music_pin: getVal('cfg-music-pin').trim(),
        music_playlists: getVal('cfg-music-playlists'),
        music_rules: getVal('cfg-music-rules'),
        music_volume: parseInt(document.getElementById('music-volume').value) || 0,
        robot_photos_enabled: getChecked('cfg-photos-enabled', true),
        robot_photo_alliance_colors: getChecked('cfg-photo-colors', false),
        robot_photo_width: parseInt(getVal('cfg-photo-width')) || 1200,
        robot_photo_height: parseInt(getVal('cfg-photo-height')) || 900,
        robot_photo_model: getVal('cfg-photo-model') || 'birefnet-512',
        robot_photo_pin: getVal('cfg-photo-pin').trim(),
        robot_photo_teams: getVal('cfg-photo-teams'),
    };
}

function setVal(id, val) {
    const el = document.getElementById(id);
    if (el) el.value = val != null ? val : '';
}

function getVal(id) {
    const el = document.getElementById(id);
    return el ? el.value : '';
}

function setChecked(id, checked) {
    const el = document.getElementById(id);
    if (el) el.checked = !!checked;
}

function getChecked(id, fallback) {
    const el = document.getElementById(id);
    return el ? el.checked : fallback;
}

function renderAdminPassword(cfg) {
    setVal('cfg-admin-password', '');
    const isSet = cfg.admin_password_set === true;
    document.getElementById('cfg-admin-password').placeholder = isSet ? 'Leave blank to keep the current one' : 'Type a new admin password';
    document.getElementById('btn-admin-password-remove').hidden = !isSet;
    let text = isSet ? 'An admin password is set (stored only as a hash). Type a new one to change it.' : 'No admin password is set.';
    if (isSet && cfg.tunnel_allow_admin === false) text += ' It is not accepted while the box below is unticked.';
    if (!isSet && !cfg.tunnel_password) text += ' Other devices can\u2019t log in until you set one.';
    setText('admin-password-status', text);
}

// --- Actions ---
async function saveConfig() {
    try {
        const cfg = getConfigFromForm();
        const newAdminPassword = getVal('cfg-admin-password');
        if (newAdminPassword) cfg.admin_password = newAdminPassword;
        await postConfig(cfg);
        const result = await API.post('save-config');
        if (newAdminPassword) await loadConfig();  // clears the field, shows "set"
        alert(result.ok ? 'Configuration saved!' + (newAdminPassword ? ' The new admin password is in use.' : '') : 'Error: ' + (result.error || 'Unknown'));
    } catch(e) {
        alert('Error saving config: ' + e.message);
    }
}

async function removeAdminPassword() {
    if (!confirm('Remove the admin password? Other devices can then only log in with the Browser Password, if one is set.')) return;
    try {
        await postConfig({ admin_password_clear: true });
        await API.post('save-config');
        await loadConfig();
    } catch(e) {
        alert('Error: ' + e.message);
    }
}

async function configureObs() {
    try {
        const cfg = getConfigFromForm();
        await postConfig(cfg);
        const result = await API.post('configure-obs');
        alert(result.ok ? 'OBS scenes configured!' : 'Failed to configure OBS scenes');
    } catch(e) {
        alert('Error: ' + e.message);
    }
}

async function startMatchbox() {
    try {
        const result = await API.post('start');
        if (!result.ok) {
            alert(result.message || result.error || 'Could not start');
        }
    } catch(e) {
        alert('Error: ' + e.message);
    }
}

async function stopMatchbox() {
    try {
        await API.post('stop');
    } catch(e) {
        alert('Error: ' + e.message);
    }
}

async function startSync() {
    try {
        const result = await API.post('sync/start');
        if (!result.ok) alert(result.error || 'Could not start sync');
    } catch(e) {
        alert('Error: ' + e.message);
    }
}

async function stopSync() {
    try {
        const result = await API.post('sync/stop');
        if (!result.ok) alert(result.error || 'Could not stop sync');
    } catch(e) {
        alert('Error: ' + e.message);
    }
}

async function startTunnel() {
    try {
        const cfg = getConfigFromForm();
        await postConfig(cfg);
        const result = await API.post('tunnel/start');
        if (!result.ok) alert(result.error || 'Could not start tunnel');
    } catch(e) {
        alert('Error: ' + e.message);
    }
}

async function stopTunnel() {
    try {
        const result = await API.post('tunnel/stop');
        if (!result.ok) alert(result.error || 'Could not stop tunnel');
    } catch(e) {
        alert('Error: ' + e.message);
    }
}

// --- Music ---
let musicVolumeDragging = false;
let musicVolumeTimer = null;

function initMusic() {
    document.getElementById('btn-music-stop').addEventListener('click', () => musicCommand('stop'));
    document.getElementById('btn-music-next').addEventListener('click', () => musicCommand('next'));
    document.getElementById('btn-music-pause').addEventListener('click', () => musicCommand('toggle'));
    const slider = document.getElementById('music-volume');
    slider.addEventListener('pointerdown', () => { musicVolumeDragging = true; });
    slider.addEventListener('pointerup', () => { musicVolumeDragging = false; });
    slider.addEventListener('input', () => {
        setText('music-volume-value', slider.value);
        clearTimeout(musicVolumeTimer);  // send at most every 150 ms while dragging
        musicVolumeTimer = setTimeout(() => musicCommand('volume', { value: parseInt(slider.value) }), 150);
    });
    loadMusic();
}

async function loadMusic() {
    try {
        const data = await API.get('music');
        renderMusicStatus(data.status || {});
        renderMusicDevices(data.devices || []);
        const problems = document.getElementById('music-problems');
        problems.textContent = '';
        (data.problems || []).forEach(text => {
            const li = document.createElement('li');
            li.textContent = text;
            problems.append(li);
        });
        const playback = document.getElementById('music-playback-problem');
        playback.hidden = !data.playback_problem;
        playback.textContent = data.playback_problem ? 'Music cannot play on this computer: ' + data.playback_problem : '';
    } catch (e) {}
}

async function musicCommand(action, body) {
    try {
        const result = await API.post('music/' + action, body || {});
        renderMusicStatus(result);
        if (!result.ok && result.error) alert('Music: ' + result.error);
    } catch (e) {
        alert('Music: ' + e.message);
    }
}

function formatSeconds(seconds) {
    const s = Math.max(0, Math.floor(seconds || 0));
    return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
}

function renderMusicStatus(m) {
    if (!m || !m.state) return;
    let stateText = 'Stopped';
    if (m.enabled === false) stateText = 'Music is off';
    else if (m.state === 'playing') stateText = 'Playing: ' + m.playlist;
    else if (m.state === 'paused') stateText = 'Paused: ' + m.playlist;
    const stateEl = document.getElementById('music-state');
    stateEl.textContent = stateText;
    stateEl.className = 'music-state ' + (m.enabled === false ? '' : m.state);
    setText('status-music', m.state === 'stopped' || m.enabled === false ? stateText : m.playlist + (m.state === 'paused' ? ' (paused)' : ''));

    const track = m.track ? `Track ${m.track_number} of ${m.track_count} \u00b7 ${m.track} \u00b7 ${formatSeconds(m.position)}` : (m.last_action ? 'Last: ' + m.last_action : '');
    setText('music-track', track);

    const error = document.getElementById('music-error');
    error.hidden = !m.error;
    error.textContent = m.error || '';

    const buttons = document.getElementById('music-playlist-buttons');
    const names = m.playlists || [];
    if (buttons.dataset.names !== JSON.stringify(names)) {
        buttons.dataset.names = JSON.stringify(names);
        buttons.textContent = '';
        if (names.length === 0) {
            const p = document.createElement('span');
            p.className = 'empty';
            p.textContent = 'No playlists yet: add them below and Save Config.';
            buttons.append(p);
        }
        names.forEach(name => {
            const b = document.createElement('button');
            b.className = 'btn btn-secondary';
            b.textContent = name;
            b.dataset.playlist = name;
            b.addEventListener('click', () => musicCommand('play', { playlist: name }));
            buttons.append(b);
        });
    }
    buttons.querySelectorAll('button').forEach(b => {
        b.classList.toggle('current', m.state !== 'stopped' && b.dataset.playlist === m.playlist);
        b.disabled = m.enabled === false;
    });

    const pause = document.getElementById('btn-music-pause');
    pause.textContent = m.state === 'paused' ? 'Resume' : 'Pause';
    pause.disabled = m.state === 'stopped';
    document.getElementById('btn-music-next').disabled = m.state === 'stopped';
    document.getElementById('btn-music-stop').disabled = m.state === 'stopped';
    if (typeof m.volume === 'number' && !musicVolumeDragging) showMusicVolume(m.volume);
}

function showMusicVolume(volume) {
    document.getElementById('music-volume').value = volume;
    setText('music-volume-value', volume);
}

function setMusicDevice(name) {
    const select = document.getElementById('cfg-music-device');
    if (name && ![...select.options].some(o => o.value === name)) {
        const option = document.createElement('option');
        option.value = name; option.textContent = name;
        select.append(option);
    }
    select.value = name;
}

function renderMusicDevices(devices) {
    const select = document.getElementById('cfg-music-device');
    const current = select.value;
    const have = [...select.options].map(o => o.value);
    devices.forEach(name => {
        if (!have.includes(name)) {
            const option = document.createElement('option');
            option.value = name; option.textContent = name;
            select.append(option);
        }
    });
    select.value = current;
}

function updateMusicUrls() {
    document.querySelectorAll('.music-url').forEach(el => {
        const prefix = getRelayPrefix() || '';
        const name = getVal('cfg-mdns-name');
        const port = parseInt(getVal('cfg-web-port')) || 80;
        const host = !prefix && name ? `http://${name}${port === 80 ? '' : ':' + port}` : window.location.origin + prefix;
        el.textContent = host + el.dataset.path;
    });
}

// --- Robot photos ---
function updatePhotosUrl() {
    showPageUrls('photos-url', '/photos/');
    showPageUrls('overlay-url', '/overlays/match.html');
    showPageUrls('overlay-full-url', '/overlays/match.html?fullscreen=1');
}

function showPageUrls(id, path) {
    const el = document.getElementById(id);
    if (!el) return;
    const prefix = getRelayPrefix() || '';
    const urls = [`${window.location.origin}${prefix}${path}`];
    const name = getVal('cfg-mdns-name');
    const port = parseInt(getVal('cfg-web-port')) || 80;
    if (!prefix && name) {
        const mdns = `http://${name}${port === 80 ? '' : ':' + port}${path}`;
        if (!urls.includes(mdns)) urls.push(mdns);
    }
    el.textContent = '';
    urls.forEach((url, i) => {
        if (i > 0) el.append(' \u00b7 ');
        const a = document.createElement('a');
        a.href = url; a.target = '_blank'; a.textContent = url;
        a.style.color = 'var(--accent)';
        el.append(a);
    });
}

async function loadPhotos() {
    try {
        renderPhotos(await API.get('photos'));
    } catch(e) {}
}

function renderPhotos(data) {
    const caps = data.capabilities || {};
    let status;
    if (caps.dependencies_ok === false) {
        status = 'Background removal unavailable: ' + (caps.problem || 'missing libraries');
    } else if (caps.problem) {
        status = 'Background removal problem: ' + caps.problem;
    } else if (caps.model_ready) {
        status = `Ready: ${caps.model_label || caps.model}, photos are ${caps.width} \u00d7 ${caps.height} px.`;
    } else {
        status = 'Model not downloaded yet. It downloads automatically with the first photo (internet needed once), or use "Download model now".';
    }
    if (caps.dependencies_ok !== false) {
        if (caps.people_problem) {
            status += ' People are NOT being removed from photos: ' + caps.people_problem;
        } else if (caps.people_removal_ready) {
            status += ' People in the photos are removed automatically.';
        } else {
            status += ` The people-removal models (${caps.people_download_mb || 212} MB) download with the next photo, or use "Download model now".`;
        }
    }
    setText('photos-model-status', status);

    const tl = data.team_list || {};
    let teamStatus;
    if (tl.count) {
        teamStatus = `${tl.count} teams available to photographers (from ${tl.source}).`;
        if (tl.source === 'settings' && tl.problem) teamStatus += ` Scoring system list not used: ${tl.problem}`;
    } else if (tl.loading) {
        teamStatus = 'Reading the team list from the scoring system...';
    } else {
        teamStatus = 'No team list: photographers type team numbers. ' + (tl.problem ? `(${tl.problem})` : '');
    }
    setText('photos-team-status', teamStatus);

    const photos = data.photos || [];
    const done = photos.filter(p => p.state === 'done').length;
    setText('photos-count', photos.length ? `(${done})` : '');

    const grid = document.getElementById('photos-grid');
    if (!grid) return;
    grid.textContent = '';
    if (photos.length === 0) {
        const p = document.createElement('p');
        p.style.color = 'var(--text-muted)';
        p.textContent = 'No robot photos yet...';
        grid.appendChild(p);
        return;
    }
    const prefix = getRelayPrefix() || '';
    photos.forEach(photo => {
        const tile = document.createElement('div');
        tile.className = 'photo-tile';

        const thumb = document.createElement('div');
        thumb.className = 'thumb';
        if (photo.has_image) {
            const img = document.createElement('img');
            img.loading = 'lazy';
            img.alt = 'Team ' + photo.team;
            img.src = `${prefix}/photos/img/thumbs/${photo.key}.png?v=${Math.round((photo.updated || 0) * 1000)}`;
            const link = document.createElement('a');
            link.href = `${prefix}/photos/img/processed/${photo.key}.png`;
            link.target = '_blank';
            link.style.display = 'contents';
            link.appendChild(img);
            thumb.appendChild(link);
        } else {
            thumb.classList.add('empty');
            thumb.textContent = photo.state === 'error' ? 'Failed' : 'Working...';
        }
        tile.appendChild(thumb);

        const name = document.createElement('div');
        name.className = 'name';
        name.textContent = 'Team ' + photo.team + (photo.name ? ' \u00b7 ' + photo.name : '') + (photo.color ? ` (${photo.color} signs)` : '');
        tile.appendChild(name);

        const badgeText = photo.state === 'error' ? 'failed'
            : (photo.state === 'queued' || photo.state === 'processing') ? 'updating'
            : (photo.state === 'done' && photo.bg_removed === false) ? 'no cut-out' : '';
        if (badgeText) {
            const badge = document.createElement('span');
            badge.className = 'badge' + (photo.state === 'error' ? ' err' : '');
            badge.textContent = badgeText;
            if (photo.message) badge.title = photo.message;
            tile.appendChild(badge);
        }
        grid.appendChild(tile);
    });
}

async function blankAction(path, done) {
    try {
        await postConfig(getConfigFromForm());  // use the login shown
        const result = await API.post(path);
        alert(result.ok ? done : 'Error: ' + (result.error || 'Unknown') + ' (see the Logs tab)');
    } catch(e) {
        alert('Error: ' + e.message);
    }
}

async function reprocessPhotos() {
    try {
        await postConfig(getConfigFromForm());  // use the size/model currently shown
        const result = await API.post('photos/reprocess');
        alert(result.ok ? `Reprocessing ${result.count} photo(s)...` : 'Error: ' + (result.error || 'Unknown'));
        setTimeout(loadPhotos, 1500);
    } catch(e) {
        alert('Error: ' + e.message);
    }
}

async function downloadPhotoModel() {
    try {
        await postConfig(getConfigFromForm());
        const result = await API.post('photos/download-model');
        alert(result.ok ? 'Downloading in the background. Progress is shown in the Logs tab.' : 'Error: ' + (result.error || 'Unknown'));
        // Check back a few times so the status line updates when the download finishes
        [5000, 15000, 30000, 60000].forEach(ms => setTimeout(loadPhotos, ms));
    } catch(e) {
        alert('Error: ' + e.message);
    }
}

// --- Log display ---
function appendLog(entry) {
    const container = document.getElementById('log-container');
    if (!container) return;

    const div = document.createElement('div');
    div.className = 'log-entry ' + (entry.level || 'INFO');
    div.textContent = `${entry.timestamp || ''} [${entry.level || 'INFO'}] ${entry.message || ''}`;
    container.appendChild(div);

    // Limit log entries to prevent memory issues
    while (container.children.length > 1000) {
        container.removeChild(container.firstChild);
    }

    if (autoScroll) {
        container.scrollTop = container.scrollHeight;
    }
}

// --- Scoring Events (debug page) ---
// Every message from the scoring system's two WebSocket streams, with its full data.
const scoring = { events: [], lastSeq: 0, paused: false, expandAll: false, summary: [], busy: false };
const SCORING_MAX = 1000;
const SCORING_STREAM_LABELS = { display: 'Display commands', match_events: 'Match events' };

function initScoringEvents() {
    ['scoring-filter-stream', 'scoring-filter-type', 'scoring-hide-pong', 'scoring-hide-backlog'].forEach((id) => {
        document.getElementById(id).addEventListener('change', renderAllScoringEvents);
    });
    document.getElementById('btn-scoring-pause').addEventListener('click', () => {
        scoring.paused = !scoring.paused;
        document.getElementById('btn-scoring-pause').textContent = scoring.paused ? 'Resume' : 'Pause';
        if (!scoring.paused) pollScoringEvents();
    });
    document.getElementById('btn-scoring-expand').addEventListener('click', () => {
        scoring.expandAll = !scoring.expandAll;
        document.getElementById('btn-scoring-expand').textContent = scoring.expandAll ? 'Collapse all' : 'Expand all';
        document.querySelectorAll('#scoring-list details').forEach((d) => { d.open = scoring.expandAll; });
    });
    document.getElementById('btn-scoring-download').addEventListener('click', downloadScoringEvents);
    document.getElementById('btn-scoring-clear').addEventListener('click', clearScoringEvents);
    setInterval(pollScoringEvents, 1000);
}

async function pollScoringEvents() {
    if (scoring.busy || scoring.paused || !document.getElementById('tab-scoring').classList.contains('active')) return;
    scoring.busy = true;
    try {
        let data = await API.get('scoring-events?after=' + scoring.lastSeq);
        if (data.last_seq < scoring.lastSeq) {
            // MatchBox was restarted: start over
            scoring.events = []; scoring.lastSeq = 0;
            data = await API.get('scoring-events?after=0');
        }
        renderScoringStreams(data.streams || {}, data.file || '');
        scoring.summary = data.summary || [];
        renderScoringSummary();
        const fresh = data.events || [];
        if (fresh.length) {
            scoring.events.push(...fresh);
            if (scoring.events.length > SCORING_MAX) scoring.events.splice(0, scoring.events.length - SCORING_MAX);
            scoring.lastSeq = fresh[fresh.length - 1].seq;
            const list = document.getElementById('scoring-list');
            for (const ev of fresh) {
                if (scoringVisible(ev)) list.prepend(scoringEventElement(ev));
            }
            while (list.childElementCount > SCORING_MAX) list.lastElementChild.remove();
            updateScoringCount();
        }
    } catch (e) {
        // not running yet, or a network blip: try again next second
    } finally {
        scoring.busy = false;
    }
}

function renderScoringStreams(streams, file) {
    setText('scoring-file', file || 'not saved');
    const box = document.getElementById('scoring-streams');
    box.textContent = '';
    for (const key of ['display', 'match_events']) {
        const st = streams[key] || {};
        const card = document.createElement('div');
        card.className = 'scoring-stream';
        const name = document.createElement('div');
        name.className = 'name';
        const dot = document.createElement('span');
        dot.className = 'dot' + (st.connected ? ' on' : '');
        name.append(dot, (st.label || SCORING_STREAM_LABELS[key]) + (key === 'display' ? ' (MatchBox acts on these)' : ' (match results for the overlay)'));
        const url = document.createElement('code');
        url.textContent = st.url || 'Not connected yet: press Start';
        card.append(name, url);
        if (!st.connected && st.error) {
            const err = document.createElement('div');
            err.className = 'err';
            err.textContent = st.error;
            card.append(err);
        }
        box.append(card);
    }
}

function renderScoringSummary() {
    const tbody = document.querySelector('#scoring-summary tbody');
    tbody.textContent = '';
    if (!scoring.summary.length) {
        const tr = document.createElement('tr');
        const td = document.createElement('td');
        td.colSpan = 5; td.className = 'muted'; td.textContent = 'No messages yet.';
        tr.append(td); tbody.append(tr);
    }
    for (const row of scoring.summary) {
        const tr = document.createElement('tr');
        tr.title = 'Show only ' + row.type + ' events';
        const cells = [row.stream_label, row.type, String(row.count), scoringTime(row.last), (row.fields || []).join(', ') || '(none)'];
        cells.forEach((text, i) => {
            const td = document.createElement('td');
            td.textContent = text;
            if (i === 1) td.className = 'type';
            if (i === 4) td.className = 'fields';
            tr.append(td);
        });
        tr.addEventListener('click', () => {
            document.getElementById('scoring-filter-type').value = row.type;
            renderAllScoringEvents();
        });
        tbody.append(tr);
    }
    setText('scoring-summary-count', scoring.summary.length ? `(${scoring.summary.length})` : '');

    // Type filter: every type seen, keeping the current choice
    const select = document.getElementById('scoring-filter-type');
    const current = select.value;
    const types = [...new Set(scoring.summary.map((r) => r.type))].sort();
    if (select.options.length - 1 !== types.length || types.some((t, i) => select.options[i + 1].value !== t)) {
        select.textContent = '';
        select.append(new Option('All types', ''));
        types.forEach((t) => select.append(new Option(t, t)));
        select.value = types.includes(current) ? current : '';
    }
}

function scoringVisible(ev) {
    const stream = getVal('scoring-filter-stream');
    const type = getVal('scoring-filter-type');
    if (stream && ev.stream !== stream) return false;
    if (type && ev.type !== type) return false;
    if (document.getElementById('scoring-hide-pong').checked && ev.type === 'pong') return false;
    if (document.getElementById('scoring-hide-backlog').checked && ev.backlog) return false;
    return true;
}

function scoringTime(t) {
    if (!t) return '--';
    const d = new Date(t * 1000);
    return d.toLocaleTimeString([], { hour12: false }) + '.' + String(d.getMilliseconds()).padStart(3, '0');
}

function scoringInfo(ev) {
    const d = ev.data;
    if (!d || typeof d !== 'object' || Array.isArray(d)) return '';
    const p = (d.params && typeof d.params === 'object') ? d.params : (d.payload && typeof d.payload === 'object') ? d.payload : {};
    const parts = [];
    const field = p.field ?? d.field;
    if (field !== undefined && field !== null) parts.push('field ' + field);
    const match = p.matchName ?? p.shortName ?? d.matchName;
    if (match) parts.push(String(match).trim());
    return parts.join(' \u00b7 ');
}

function scoringEventElement(ev) {
    const details = document.createElement('details');
    details.className = 'sev';
    details.open = scoring.expandAll;
    const summary = document.createElement('summary');
    const parts = [
        ['t', scoringTime(ev.time)],
        ['stream ' + ev.stream, SCORING_STREAM_LABELS[ev.stream] || ev.stream],
        ['type', ev.type],
        ['info', scoringInfo(ev)],
    ];
    if (ev.backlog) parts.push(['tag', 'backlog']);
    for (const [cls, text] of parts) {
        if (!text) continue;
        const span = document.createElement('span');
        span.className = cls;
        span.textContent = text;
        summary.append(span);
    }
    const pre = document.createElement('pre');
    pre.textContent = ev.data !== null && ev.data !== undefined ? JSON.stringify(ev.data, null, 2) : String(ev.raw);
    details.append(summary, pre);
    return details;
}

function renderAllScoringEvents() {
    const list = document.getElementById('scoring-list');
    list.textContent = '';
    for (let i = scoring.events.length - 1; i >= 0; i--) {
        if (scoringVisible(scoring.events[i])) list.append(scoringEventElement(scoring.events[i]));
    }
    updateScoringCount();
}

function updateScoringCount() {
    const shown = document.getElementById('scoring-list').childElementCount;
    setText('scoring-count', scoring.events.length ? `(${shown} shown of ${scoring.events.length})` : '');
}

function downloadScoringEvents() {
    const blob = new Blob([JSON.stringify(scoring.events, null, 2)], { type: 'application/json' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'scoring-events-' + new Date().toISOString().replace(/[:.]/g, '-') + '.json';
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

async function clearScoringEvents() {
    if (!confirm('Clear the events shown here? (The file on the MatchBox computer keeps them.)')) return;
    try { await API.post('scoring-events/clear'); } catch (e) {}
    scoring.events = [];
    scoring.summary = [];
    renderScoringSummary();
    renderAllScoringEvents();
}
