// Rule editors for the Companion mappings and the music rules: one row per rule, with a dropdown
// of scoring system messages and a dropdown of actions for it.
//
// The settings are still the text MatchBox has always stored (companion_mappings, music_rules):
// each editor reads its hidden textarea, and writes it back (firing an 'input' event, so the form
// counts as edited) whenever a row changes. "Edit as text" shows the textarea itself. Lines the
// rows can't show (comments, typos) are kept as they are.

const RULE_OPTIONS_FALLBACK = {
    events: [
        { name: 'SHOW_PREVIEW', label: 'Match preview shown on the audience display' },
        { name: 'MATCH_LOAD', label: 'Match loaded on the field' },
        { name: 'SHOW_MATCH', label: 'Match screen shown on the audience display' },
        { name: 'START_MATCH', label: 'Match started (audience display)' },
        { name: 'MATCH_START', label: 'Match started (match events)' },
        { name: 'MATCH_ABORT', label: 'Match aborted' },
        { name: 'MATCH_END', label: 'Match timer ran out (MatchBox)' },
        { name: 'MATCH_COMMIT', label: 'Scores committed' },
        { name: 'MATCH_POST', label: 'Results posted' },
    ],
    companion_actions: [
        { name: 'press', label: 'Press button' },
        { name: 'down', label: 'Hold button down' },
        { name: 'up', label: 'Release button' },
        { name: 'rotate-left', label: 'Rotate left' },
        { name: 'rotate-right', label: 'Rotate right' },
    ],
    music_actions: [
        { name: 'play', label: 'Play playlist', argument: 'playlist' },
        { name: 'stop', label: 'Stop', argument: '' },
        { name: 'pause', label: 'Pause', argument: '' },
        { name: 'resume', label: 'Resume', argument: '' },
        { name: 'next', label: 'Next track', argument: '' },
        { name: 'volume', label: 'Set volume', argument: 'volume' },
    ],
};
let ruleOptions = RULE_OPTIONS_FALLBACK;
const OTHER_EVENT = '__other__';
const EVENT_NAME_RE = /^[A-Za-z0-9_]+$/;

// --- Parsing and writing the text formats (companion.parse_mappings, music.parse_rules)

function parseCompanionText(text) {
    const rows = [], kept = [];
    for (const line of (text || '').split('\n')) {
        const body = line.split('#')[0].trim();
        const m = body.match(/^([A-Za-z0-9_]+)\s*=\s*(.+)$/);
        const parts = m ? m[2].split(',').map(p => p.trim().match(/^(?:([a-z-]+)\s+)?(\d{1,3})\s*\/\s*(\d{1,3})\s*\/\s*(\d{1,3})$/i)) : [];
        const actions = ruleOptions.companion_actions.map(a => a.name);
        if (!m || parts.some(p => !p || !actions.includes((p[1] || 'press').toLowerCase()))) {
            if (line.trim()) kept.push(line);  // comments and lines the rows can't show (a comment after a mapping is dropped)
            continue;
        }
        for (const p of parts) {
            rows.push({ event: m[1].toUpperCase(), action: (p[1] || 'press').toLowerCase(), page: +p[2], row: +p[3], column: +p[4] });
        }
    }
    return { rows, kept };
}

function companionRowText(r) {
    const loc = `${r.page}/${r.row}/${r.column}`;
    return `${r.event} = ${r.action === 'press' ? '' : r.action + ' '}${loc}`;
}

function parseMusicText(text) {
    const rows = [], kept = [];
    const actions = ruleOptions.music_actions.map(a => a.name);
    for (const line of (text || '').split('\n')) {
        const body = line.trim();
        const m = body.match(/^([A-Za-z0-9_]+)\s*=\s*(\S+)\s*(.*)$/);
        const action = m ? m[2].toLowerCase() : '';
        if (body.startsWith('#') || !m || !actions.includes(action)) {
            if (body) kept.push(line);
            continue;
        }
        rows.push({ event: m[1].toUpperCase(), action, argument: m[3].trim() });
    }
    return { rows, kept };
}

function musicRowText(r) {
    return `${r.event} = ${r.action}${r.argument ? ' ' + r.argument : ''}`;
}

// Playlist names from the playlists box (music.parse_playlists: "Name = folder", or a folder alone)
function musicPlaylistNames() {
    const names = [];
    for (const line of getVal('cfg-music-playlists').split('\n')) {
        const body = line.trim();
        if (!body || body.startsWith('#')) continue;
        let name = '', folder = body;
        if (body.includes('=')) [name, folder] = [body.slice(0, body.indexOf('=')).trim(), body.slice(body.indexOf('=') + 1).trim()];
        folder = folder.replace(/^["']|["']$/g, '').replace(/[\\/]+$/, '');
        if (!name) name = folder.split(/[\\/]/).pop() || folder;
        if (folder && !names.some(n => n.toLowerCase() === name.toLowerCase())) names.push(name);
    }
    return names;
}

// --- The editor

class RuleEditor {
    constructor({ textareaId, containerId, kind }) {
        this.textarea = document.getElementById(textareaId);
        this.container = document.getElementById(containerId);
        this.kind = kind;  // 'companion' or 'music'
        this.rows = [];
        this.kept = [];
        this.textMode = false;
        this.textarea.hidden = true;
        this.textarea.addEventListener('input', () => { if (!this.writing) this.dirtyText = true; });
    }

    parse(text) { return this.kind === 'companion' ? parseCompanionText(text) : parseMusicText(text); }

    rowText(r) { return this.kind === 'companion' ? companionRowText(r) : musicRowText(r); }

    // Show the textarea's text as rows
    load() {
        const { rows, kept } = this.parse(this.textarea.value);
        this.rows = rows;
        this.kept = kept;
        this.dirtyText = false;
        this.render();
    }

    // Rows -> textarea, and tell the form it was edited
    write() {
        const lines = [...this.kept, ...this.rows.filter(r => r.event).map(r => this.rowText(r))];
        this.writing = true;
        this.textarea.value = lines.length ? lines.join('\n') + '\n' : '';
        this.textarea.dispatchEvent(new Event('input', { bubbles: true }));
        this.writing = false;
    }

    newRow() {
        const last = this.rows[this.rows.length - 1];
        if (this.kind === 'companion') {
            return { event: '', action: 'press', page: last ? last.page : 1, row: last ? last.row : 0, column: last ? last.column + 1 : 0 };
        }
        const playlists = musicPlaylistNames();
        return { event: '', action: playlists.length ? 'play' : 'stop', argument: playlists[0] || '' };
    }

    setTextMode(on) {
        if (!on && this.dirtyText) this.load();  // back from the text: show what was typed
        this.textMode = on;
        this.textarea.hidden = !on;
        this.render();
    }

    render() {
        const c = this.container;
        c.innerHTML = '';
        if (!this.textMode) {
            const list = document.createElement('div');
            list.className = 'rule-list';
            if (!this.rows.length) {
                const empty = document.createElement('div');
                empty.className = 'rule-empty';
                empty.textContent = this.kind === 'companion' ? 'No buttons yet.' : 'No rules yet.';
                list.appendChild(empty);
            }
            this.rows.forEach((r, i) => list.appendChild(this.renderRow(r, i)));
            c.appendChild(list);
            const unshown = this.kept.filter(l => !l.trim().startsWith('#'));
            if (unshown.length) {
                const note = document.createElement('p');
                note.className = 'rule-note';
                note.textContent = `${unshown.length} line${unshown.length > 1 ? 's' : ''} can't be shown here (kept as they are; use Edit as text): ` + unshown.join(' · ');
                c.appendChild(note);
            }
        }
        const buttons = document.createElement('div');
        buttons.className = 'rule-buttons';
        if (!this.textMode) {
            buttons.appendChild(button(this.kind === 'companion' ? '+ Add button' : '+ Add rule', 'btn btn-secondary btn-sm', () => {
                this.rows.push(this.newRow());
                this.render();
                const selects = c.querySelectorAll('.rule-event');
                if (selects.length) selects[selects.length - 1].focus();
            }));
        }
        buttons.appendChild(button(this.textMode ? 'Back to the list' : 'Edit as text', 'btn btn-link btn-sm', () => this.setTextMode(!this.textMode)));
        c.appendChild(buttons);
    }

    renderRow(r, i) {
        const row = document.createElement('div');
        row.className = 'rule-row';
        const changed = () => this.write();

        // The message: a known one, one seen from the scoring system, or typed in ("Other...")
        const eventSelect = document.createElement('select');
        eventSelect.className = 'rule-event';
        eventSelect.setAttribute('aria-label', 'Scoring system message');
        const known = ruleOptions.events.map(e => e.name);
        const custom = r.event && !known.includes(r.event);
        addOption(eventSelect, '', 'Choose a message…', true);
        for (const e of ruleOptions.events) addOption(eventSelect, e.name, `${e.name} – ${e.label}`);
        addOption(eventSelect, OTHER_EVENT, 'Other message…');
        eventSelect.value = custom || r.typing ? OTHER_EVENT : r.event;
        const eventInput = document.createElement('input');
        eventInput.type = 'text';
        eventInput.className = 'rule-event-other';
        eventInput.placeholder = 'MESSAGE_TYPE';
        eventInput.value = custom ? r.event : '';
        eventInput.hidden = eventSelect.value !== OTHER_EVENT;
        eventInput.setAttribute('aria-label', 'Message type');
        eventSelect.addEventListener('change', () => {
            r.typing = eventSelect.value === OTHER_EVENT;
            eventInput.hidden = !r.typing;
            r.event = r.typing ? eventInput.value.trim().toUpperCase() : eventSelect.value;
            if (r.typing) eventInput.focus();
            changed();
        });
        eventInput.addEventListener('input', () => {
            const v = eventInput.value.trim().toUpperCase();
            r.event = EVENT_NAME_RE.test(v) ? v : '';
            eventInput.classList.toggle('invalid', !!v && !r.event);
            changed();
        });
        row.append(eventSelect, eventInput, arrow());

        // The action, and what it needs
        const actionSelect = document.createElement('select');
        actionSelect.className = 'rule-action';
        actionSelect.setAttribute('aria-label', 'Action');
        const actions = this.kind === 'companion' ? ruleOptions.companion_actions : ruleOptions.music_actions;
        for (const a of actions) addOption(actionSelect, a.name, a.label);
        actionSelect.value = r.action;
        row.appendChild(actionSelect);

        if (this.kind === 'companion') {
            actionSelect.addEventListener('change', () => { r.action = actionSelect.value; changed(); });
            for (const [key, label, min] of [['page', 'Page', 1], ['row', 'Row', 0], ['column', 'Column', 0]]) {
                const wrap = document.createElement('label');
                wrap.className = 'rule-num';
                wrap.append(label + ' ');
                const input = document.createElement('input');
                input.type = 'number';
                input.min = min;
                input.max = 999;
                input.value = r[key];
                input.addEventListener('input', () => {
                    const v = parseInt(input.value);
                    if (!isNaN(v) && v >= min && v <= 999) { r[key] = v; changed(); }
                });
                wrap.appendChild(input);
                row.appendChild(wrap);
            }
        } else {
            const argument = document.createElement('span');
            argument.className = 'rule-argument';
            const renderArgument = () => {
                argument.innerHTML = '';
                const kind = (actions.find(a => a.name === r.action) || {}).argument;
                if (kind === 'playlist') {
                    const select = document.createElement('select');
                    select.setAttribute('aria-label', 'Playlist');
                    const names = musicPlaylistNames();
                    addOption(select, '', names.length ? 'Choose a playlist\u2026' : 'Add a playlist first', true);
                    for (const n of names) addOption(select, n, n);
                    if (r.argument && !names.some(n => n.toLowerCase() === r.argument.toLowerCase())) {
                        addOption(select, r.argument, `${r.argument} (not in the playlists)`);
                    }
                    const match = names.find(n => n.toLowerCase() === (r.argument || '').toLowerCase());
                    select.value = match || r.argument || '';
                    select.addEventListener('change', () => { r.argument = select.value; changed(); });
                    argument.appendChild(select);
                } else if (kind === 'volume') {
                    const input = document.createElement('input');
                    input.type = 'number';
                    input.min = 0;
                    input.max = 100;
                    input.setAttribute('aria-label', 'Volume (0-100)');
                    input.value = /^\d+$/.test(r.argument || '') ? r.argument : '';
                    input.addEventListener('input', () => {
                        const v = parseInt(input.value);
                        if (!isNaN(v) && v >= 0 && v <= 100) { r.argument = String(v); changed(); }
                    });
                    argument.append(input, ' %');
                }
            };
            actionSelect.addEventListener('change', () => {
                r.action = actionSelect.value;
                const kind = (actions.find(a => a.name === r.action) || {}).argument;
                r.argument = kind === 'playlist' ? (musicPlaylistNames()[0] || '') : kind === 'volume' ? '60' : '';
                renderArgument();
                changed();
            });
            renderArgument();
            row.appendChild(argument);
        }

        const remove = button('✕', 'btn btn-secondary btn-sm rule-remove', () => {
            this.rows.splice(i, 1);
            this.write();
            this.render();
        });
        remove.title = 'Remove';
        remove.setAttribute('aria-label', 'Remove');
        row.appendChild(remove);
        return row;
    }
}

function addOption(select, value, text, disabled) {
    const o = document.createElement('option');
    o.value = value;
    o.textContent = text;
    if (disabled) o.disabled = true;
    select.appendChild(o);
}

function button(text, className, onClick) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = className;
    b.textContent = text;
    b.addEventListener('click', onClick);
    return b;
}

function arrow() {
    const s = document.createElement('span');
    s.className = 'rule-arrow';
    s.textContent = '→';
    return s;
}

const ruleEditors = {};

function initRuleEditors() {
    ruleEditors.companion = new RuleEditor({ textareaId: 'cfg-companion-mappings', containerId: 'companion-rules', kind: 'companion' });
    ruleEditors.music = new RuleEditor({ textareaId: 'cfg-music-rules', containerId: 'music-rules', kind: 'music' });
    loadRuleEditors();
    // The playlist dropdowns follow the playlists box
    document.getElementById('cfg-music-playlists').addEventListener('input', () => {
        if (!ruleEditors.music.textMode) ruleEditors.music.render();
    });
    loadRuleOptions();
}

// After the settings form is filled in: show the (new) text as rows
function loadRuleEditors() {
    for (const editor of Object.values(ruleEditors)) editor.load();
}

// The events (with any other types the scoring system has sent) and actions, from MatchBox
async function loadRuleOptions() {
    try {
        const options = await API.get('rule-options');
        if (options && Array.isArray(options.events)) {
            ruleOptions = options;
            for (const editor of Object.values(ruleEditors)) editor.render();
        }
    } catch (e) { /* keep the built-in list */ }
}
