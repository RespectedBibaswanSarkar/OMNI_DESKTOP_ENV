import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Graphene from 'gi://Graphene';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import Soup from 'gi://Soup?version=3.0';
import St from 'gi://St';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const BUS_NAME = 'org.omni.Bridge';
const OBJ_PATH = '/org/omni/Bridge';

const IFACE = `<node>
<interface name="org.omni.Bridge">
  <method name="Ping"><arg type="s" direction="out" name="pong"/></method>
  <method name="ListWindows"><arg type="s" direction="out" name="json"/></method>
  <method name="ActiveWindow"><arg type="s" direction="out" name="json"/></method>
  <method name="ActiveWorkspace"><arg type="i" direction="out" name="index"/></method>
  <method name="Focus"><arg type="t" direction="in" name="id"/><arg type="b" direction="out" name="ok"/></method>
  <method name="Close"><arg type="t" direction="in" name="id"/><arg type="b" direction="out" name="ok"/></method>
  <method name="MoveToWorkspace"><arg type="t" direction="in" name="id"/><arg type="i" direction="in" name="index"/><arg type="b" direction="out" name="ok"/></method>
  <method name="SwitchWorkspace"><arg type="i" direction="in" name="index"/><arg type="b" direction="out" name="ok"/></method>
  <method name="Toggle"><arg type="b" direction="out" name="visible"/></method>
</interface>
</node>`;

export default class OmniBridge extends Extension {
    enable() {
        this._settings = this.getSettings();
        this._http = new Soup.Session();
        this._visible = false;
        this._modal = null;
        this._pollId = 0;
        this._activeTaskId = null;
        this._listening = false;
        this._micTimers = [];

        this._buildBar();

        Main.wm.addKeybinding(
            'toggle-bar',
            this._settings,
            Meta.KeyBindingFlags.NONE,
            Shell.ActionMode.NORMAL,
            () => this._toggleBar()
        );

        this._impl = {
            Ping: () => 'pong',
            ListWindows: () => JSON.stringify(this._windows().map(w => this._describe(w))),
            ActiveWindow: () => {
                const w = global.display.focus_window;
                return JSON.stringify(w && this._isNormal(w) ? this._describe(w) : {});
            },
            ActiveWorkspace: () => global.workspace_manager.get_active_workspace_index(),
            Focus: id => this._withWindow(id, w => { Main.activateWindow(w); return true; }),
            Close: id => this._withWindow(id, w => { w.delete(global.get_current_time()); return true; }),
            MoveToWorkspace: (id, index) => this._withWindow(id, w => {
                if (index < 0 || index >= global.workspace_manager.get_n_workspaces())
                    return false;
                w.change_workspace_by_index(index, false);
                return true;
            }),
            SwitchWorkspace: index => {
                const ws = global.workspace_manager.get_workspace_by_index(index);
                if (!ws)
                    return false;
                ws.activate(global.get_current_time());
                return true;
            },
            Toggle: () => {
                this._toggleBar();
                return this._visible;
            },
        };
        this._dbus = Gio.DBusExportedObject.wrapJSObject(IFACE, this._impl);
        this._dbus.export(Gio.DBus.session, OBJ_PATH);
        this._owner = Gio.bus_own_name_on_connection(
            Gio.DBus.session,
            BUS_NAME,
            Gio.BusNameOwnerFlags.NONE,
            null,
            null
        );
    }

    disable() {
        this._stopPolling();
        this._stopMicAnim();
        this._popModal();
        Main.wm.removeKeybinding('toggle-bar');

        if (this._bar) {
            Main.layoutManager.removeChrome(this._bar);
            this._bar.destroy();
            this._bar = null;
        }
        if (this._http) {
            this._http.abort();
            this._http = null;
        }
        if (this._dbus) {
            this._dbus.unexport();
            this._dbus = null;
        }
        if (this._owner) {
            Gio.bus_unown_name(this._owner);
            this._owner = 0;
        }
        this._impl = null;
        this._settings = null;
    }

    _buildBar() {
        this._bar = new St.BoxLayout({
            style_class: 'omni-bar-container',
            vertical: true,
            reactive: true,
            can_focus: true,
            visible: false,
            opacity: 0,
        });

        this._bar.connect('key-press-event', (_actor, event) => {
            if (event.get_key_symbol() === Clutter.KEY_Escape) {
                this._hideBar();
                return Clutter.EVENT_STOP;
            }
            return Clutter.EVENT_PROPAGATE;
        });

        const inputRow = new St.BoxLayout({
            style_class: 'omni-bar-input-row',
            vertical: false,
            x_expand: true,
        });

        this._entry = new St.Entry({
            style_class: 'omni-bar-entry',
            hint_text: 'Ask OMNI anything...',
            can_focus: true,
            x_expand: true,
        });
        this._entry.clutter_text.connect('activate', () => {
            const text = this._entry.get_text().trim();
            if (text)
                this._submitGoal(text);
        });

        this._micBtn = new St.Button({
            style_class: 'omni-bar-mic-btn',
            can_focus: true,
            reactive: true,
        });
        const micBarsBox = new St.BoxLayout({
            style_class: 'omni-bar-mic-bars',
            vertical: false,
            y_align: Clutter.ActorAlign.CENTER,
            x_align: Clutter.ActorAlign.CENTER,
        });
        this._micBars = [];
        for (let i = 0; i < 5; i++) {
            const bar = new St.Widget({
                style_class: 'omni-bar-mic-bar',
                pivot_point: new Graphene.Point({x: 0.5, y: 0.5}),
            });
            this._micBars.push(bar);
            micBarsBox.add_child(bar);
        }
        this._micBtn.set_child(micBarsBox);
        this._micBtn.connect('clicked', () => this._triggerVoice());

        inputRow.add_child(this._entry);
        inputRow.add_child(this._micBtn);
        this._bar.add_child(inputRow);

        this._resultsBox = new St.BoxLayout({
            style_class: 'omni-bar-results',
            vertical: true,
            visible: false,
            opacity: 0,
            x_expand: true,
        });

        this._statusLabel = new St.Label({
            style_class: 'omni-bar-status',
            text: '',
            x_expand: true,
        });
        this._chipsBox = new St.BoxLayout({
            style_class: 'omni-bar-chips',
            vertical: false,
            x_expand: true,
        });
        this._tasksBox = new St.BoxLayout({
            style_class: 'omni-bar-task-list',
            vertical: true,
            x_expand: true,
        });
        this._confirmCard = new St.BoxLayout({
            style_class: 'omni-bar-confirm-card',
            vertical: true,
            visible: false,
            x_expand: true,
        });

        this._resultsBox.add_child(this._statusLabel);
        this._resultsBox.add_child(this._chipsBox);
        this._resultsBox.add_child(this._tasksBox);
        this._resultsBox.add_child(this._confirmCard);
        this._bar.add_child(this._resultsBox);

        Main.layoutManager.addTopChrome(this._bar);
    }

    _positionBar() {
        const monitor = Main.layoutManager.primaryMonitor;
        if (!monitor || !this._bar)
            return;
        const width = Math.min(720, monitor.width - 80);
        this._bar.set_width(width);
        const [, natHeight] = this._bar.get_preferred_height(width);
        const barHeight = Math.max(60, natHeight);
        const x = monitor.x + Math.round((monitor.width - width) / 2);
        const y = monitor.y + monitor.height - 140 - barHeight;
        this._bar.set_position(x, Math.max(monitor.y + 40, y));
    }

    _toggleBar() {
        if (this._visible)
            this._hideBar();
        else
            this._showBar();
    }

    _showBar() {
        if (!this._bar || this._visible)
            return;
        this._visible = true;
        this._positionBar();
        this._bar.visible = true;
        this._bar.opacity = 0;
        this._bar.translation_y = 24;

        if (!this._modal) {
            this._modal = Main.pushModal(this._bar, {
                actionMode: Shell.ActionMode.NORMAL,
            });
        }

        this._bar.ease({
            translation_y: 0,
            opacity: 255,
            duration: 180,
            mode: Clutter.AnimationMode.EASE_OUT_CUBIC,
            onComplete: () => {
                if (this._entry)
                    this._entry.grab_key_focus();
            },
        });
    }

    _hideBar() {
        if (!this._bar || !this._visible)
            return;
        this._visible = false;
        this._stopPolling();
        this._stopMicAnim();
        this._popModal();

        this._bar.ease({
            translation_y: 24,
            opacity: 0,
            duration: 140,
            mode: Clutter.AnimationMode.EASE_IN_CUBIC,
            onComplete: () => {
                if (this._bar && !this._visible)
                    this._bar.visible = false;
            },
        });
    }

    _popModal() {
        if (this._modal) {
            Main.popModal(this._modal);
            this._modal = null;
        }
    }

    _expandResults() {
        if (!this._resultsBox)
            return;
        if (!this._resultsBox.visible) {
            this._resultsBox.visible = true;
            this._resultsBox.opacity = 0;
            this._resultsBox.ease({
                opacity: 255,
                duration: 200,
                mode: Clutter.AnimationMode.EASE_OUT_CUBIC,
            });
        }
        this._positionBar();
    }

    _daemonUrl() {
        const raw = this._settings ? this._settings.get_string('daemon-url') : 'http://127.0.0.1:8000';
        return (raw || 'http://127.0.0.1:8000').replace(/\/+$/, '');
    }

    _requestJson(method, path, bodyObj, callback) {
        if (!this._http)
            return;
        const url = `${this._daemonUrl()}${path}`;
        const msg = Soup.Message.new(method, url);
        if (!msg) {
            callback(new Error('Invalid daemon URL'), null);
            return;
        }
        if (bodyObj !== null && bodyObj !== undefined) {
            const bytes = new GLib.Bytes(new TextEncoder().encode(JSON.stringify(bodyObj)));
            msg.set_request_body_from_bytes('application/json', bytes);
        }
        this._http.send_and_read_async(msg, GLib.PRIORITY_DEFAULT, null, (session, res) => {
            try {
                const bytes = session.send_and_read_finish(res);
                const status = msg.get_status();
                const text = new TextDecoder().decode(bytes.get_data());
                const data = text ? JSON.parse(text) : {};
                if (status >= 400)
                    callback(new Error(data.detail || `HTTP ${status}`), data);
                else
                    callback(null, data);
            } catch (err) {
                callback(err, null);
            }
        });
    }

    _submitGoal(goal) {
        this._stopPolling();
        this._setStatus('Submitting...', false);
        this._expandResults();
        this._requestJson('POST', '/api/tasks', {goal}, (err, data) => {
            if (err) {
                this._setStatus('omnid offline', true);
                return;
            }
            this._activeTaskId = data.task_id;
            this._renderTaskState(data);
            this._startPolling(data.task_id);
        });
    }

    _triggerVoice() {
        if (this._listening)
            return;
        this._listening = true;
        this._startMicAnim();
        this._setStatus('Listening...', false);
        this._expandResults();
        this._requestJson('POST', '/api/voice/listen', {}, (err, data) => {
            this._listening = false;
            this._stopMicAnim();
            if (err) {
                this._setStatus('omnid offline', true);
                return;
            }
            if (data && data.text && this._entry)
                this._entry.set_text(data.text);
            if (data && data.task_id) {
                this._activeTaskId = data.task_id;
                this._startPolling(data.task_id);
            } else {
                this._setStatus('No speech detected', false);
            }
        });
    }

    _startMicAnim() {
        this._stopMicAnim();
        if (this._micBtn)
            this._micBtn.add_style_class_name('listening');
        const animateBar = (bar, delayMs) => {
            const id = GLib.timeout_add(GLib.PRIORITY_DEFAULT, delayMs, () => {
                if (!this._listening)
                    return GLib.SOURCE_REMOVE;
                const loop = () => {
                    if (!this._listening || !bar)
                        return;
                    bar.ease({
                        scale_y: 1.8,
                        duration: 240,
                        mode: Clutter.AnimationMode.EASE_IN_OUT_SINE,
                        onComplete: () => {
                            if (!this._listening || !bar)
                                return;
                            bar.ease({
                                scale_y: 0.55,
                                duration: 240,
                                mode: Clutter.AnimationMode.EASE_IN_OUT_SINE,
                                onComplete: loop,
                            });
                        },
                    });
                };
                loop();
                return GLib.SOURCE_REMOVE;
            });
            this._micTimers.push(id);
        };
        this._micBars.forEach((bar, idx) => animateBar(bar, idx * 90));
    }

    _stopMicAnim() {
        for (const id of this._micTimers)
            GLib.source_remove(id);
        this._micTimers = [];
        if (this._micBtn)
            this._micBtn.remove_style_class_name('listening');
        for (const bar of this._micBars) {
            bar.remove_all_transitions();
            bar.scale_y = 1.0;
        }
    }

    _startPolling(taskId) {
        this._stopPolling();
        this._pollId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 400, () => {
            if (!this._visible || this._activeTaskId !== taskId)
                return GLib.SOURCE_REMOVE;
            this._requestJson('GET', `/api/tasks/${taskId}`, null, (err, data) => {
                if (err) {
                    this._setStatus('omnid offline', true);
                    this._stopPolling();
                    return;
                }
                this._renderTaskState(data);
                if (data.status === 'completed' || data.status === 'failed' || data.status === 'cancelled')
                    this._stopPolling();
            });
            return GLib.SOURCE_CONTINUE;
        });
    }

    _stopPolling() {
        if (this._pollId) {
            GLib.source_remove(this._pollId);
            this._pollId = 0;
        }
    }

    _setStatus(text, isOffline) {
        if (!this._statusLabel)
            return;
        this._statusLabel.set_text(text);
        if (isOffline)
            this._statusLabel.add_style_class_name('offline');
        else
            this._statusLabel.remove_style_class_name('offline');
    }

    _renderTaskState(data) {
        if (!data)
            return;
        const stage = data.stage || data.status || 'running';
        this._setStatus(`${stage}${data.summary ? ` — ${data.summary}` : ''}`, false);

        this._chipsBox.destroy_all_children();
        const stages = ['plan', 'route', 'execute', 'verify'];
        for (const s of stages) {
            const chip = new St.Label({
                style_class: `omni-bar-chip${stage === s ? ' active' : data.status === 'completed' ? ' done' : ''}`,
                text: s,
            });
            this._chipsBox.add_child(chip);
        }

        this._tasksBox.destroy_all_children();
        const graphTasks = (data.graph && Array.isArray(data.graph.tasks)) ? data.graph.tasks : [];
        const rows = graphTasks.length > 0 ? graphTasks : (Array.isArray(data.plan) ? data.plan : []);
        for (const item of rows.slice(0, 6)) {
            const row = new St.BoxLayout({style_class: 'omni-bar-task-row', vertical: false, x_expand: true});
            const label = new St.Label({
                style_class: 'omni-bar-task-text',
                text: item.text || item.action || item.goal || String(item.id || ''),
                x_expand: true,
            });
            const state = new St.Label({
                style_class: 'omni-bar-task-state',
                text: item.status || item.kind || '',
            });
            row.add_child(label);
            row.add_child(state);
            this._tasksBox.add_child(row);
        }

        this._renderConfirmCard(data);
        this._expandResults();
    }

    _renderConfirmCard(data) {
        this._confirmCard.destroy_all_children();
        const needs = (data.graph && data.graph.needs_input) || data.pending_confirmation || null;
        if (!needs) {
            this._confirmCard.visible = false;
            return;
        }
        this._confirmCard.visible = true;
        this._confirmCard.add_child(new St.Label({
            style_class: 'omni-bar-confirm-title',
            text: 'Needs your input',
        }));
        this._confirmCard.add_child(new St.Label({
            style_class: 'omni-bar-confirm-body',
            text: needs.prompt || needs.action || needs.reason || 'Confirm action to continue',
        }));

        const actions = new St.BoxLayout({style_class: 'omni-bar-confirm-actions', vertical: false});
        const choices = Array.isArray(needs.choices) ? needs.choices : [];
        if (choices.length > 0) {
            for (const ch of choices) {
                const btn = new St.Button({
                    style_class: 'omni-bar-btn-choice',
                    label: String(ch.label || ch),
                    can_focus: true,
                });
                btn.connect('clicked', () => this._sendConfirm(data.task_id, true, ch.value ?? ch));
                actions.add_child(btn);
            }
        } else {
            const approveBtn = new St.Button({style_class: 'omni-bar-btn-approve', label: 'Approve', can_focus: true});
            approveBtn.connect('clicked', () => this._sendConfirm(data.task_id, true, null));
            const denyBtn = new St.Button({style_class: 'omni-bar-btn-deny', label: 'Deny', can_focus: true});
            denyBtn.connect('clicked', () => this._sendConfirm(data.task_id, false, null));
            actions.add_child(approveBtn);
            actions.add_child(denyBtn);
        }
        this._confirmCard.add_child(actions);
    }

    _sendConfirm(taskId, approve, choice) {
        if (!taskId)
            return;
        const body = choice !== null && choice !== undefined ? {approve, choice} : {approve};
        this._requestJson('POST', `/api/tasks/${taskId}/confirm`, body, err => {
            if (err)
                this._setStatus('omnid offline', true);
            else
                this._confirmCard.visible = false;
        });
    }

    _isNormal(w) {
        return w.get_window_type() === Meta.WindowType.NORMAL && !w.is_skip_taskbar();
    }

    _windows() {
        return global.get_window_actors().map(a => a.meta_window).filter(w => w && this._isNormal(w));
    }

    _describe(w) {
        const ws = w.get_workspace();
        return {
            id: w.get_id(),
            title: w.get_title() ?? '',
            class: w.get_wm_class() ?? '',
            app: w.get_gtk_application_id() ?? '',
            workspace: ws ? ws.index() : -1,
            pid: w.get_pid(),
            focused: global.display.focus_window === w,
        };
    }

    _withWindow(id, fn) {
        const w = this._windows().find(x => x.get_id() === Number(id));
        return w ? fn(w) : false;
    }
}
