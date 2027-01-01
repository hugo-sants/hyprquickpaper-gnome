import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import {OverviewBackground} from './overview.js';

export const PLAYER = 'io.github.hugo_sants.HyprQuickPaper.Player';
export const OBJECT = '/io/github/hugo_sants/HyprQuickPaper/Player';

const BRIDGE = 'org.gnome.Shell.Extensions.HyprQuickPaper';
const INTERFACE = `<node><interface name="${BRIDGE}">
    <method name="CanPlay"><arg direction="out" type="b"/></method>
</interface></node>`;

export class DesktopSession {
    constructor({pauseMaximized = true} = {}) {
        this.pauseMaximized = pauseMaximized;
        this._windows = new Set();
        this._idle = 0;
        this._disabled = false;
        this._checked = false;
        this._bridge = Gio.DBusExportedObject.wrapJSObject(INTERFACE, {
            CanPlay: () => this._supported(),
        });
        this._bridge.export(Gio.DBus.session, '/org/gnome/Shell/Extensions/HyprQuickPaper');
        Main.layoutManager.connectObject('monitors-changed', () => {
            if (Main.layoutManager._startingUp)
                return;
            if (!this._supported()) {
                this._stop();
                this._checked = false;
            } else {
                this._restore();
                this._queue();
            }
        }, this);
        global.window_manager.connectObject('map', (_manager, actor) => {
            if (actor.get_meta_window()?.get_gtk_application_id() === PLAYER)
                this.attach(actor);
        }, this);
        if (Main.layoutManager._startingUp) {
            Main.layoutManager.connectObject('startup-complete', () => this._restore(), this);
        } else {
            this._restore();
        }
    }

    _supported() {
        return !this._disabled && Main.layoutManager.monitors.length === 1 &&
            Meta.is_wayland_compositor?.() !== false;
    }

    _restore() {
        if (this._checked || !this._supported())
            return;
        this._checked = true;
        for (const actor of global.get_window_actors()) {
            if (actor.get_meta_window()?.get_gtk_application_id() === PLAYER) {
                this.attach(actor);
                return;
            }
        }
        if (this._actor)
            return;
        const player = GLib.build_filenamev([GLib.get_user_data_dir(),
            'hyprquickpaper-gnome', 'hyprquickpaper-player']);
        const state = GLib.build_filenamev([GLib.get_user_state_dir(),
            'hyprquickpaper-gnome', 'last-video']);
        if (!GLib.file_test(state, GLib.FileTest.IS_REGULAR) ||
            !GLib.file_test(player, GLib.FileTest.IS_EXECUTABLE))
            return;
        try {
            const launcher = new Gio.SubprocessLauncher({flags: Gio.SubprocessFlags.NONE});
            launcher.setenv('GDK_BACKEND', 'wayland', true);
            launcher.spawnv([player, 'restore']);
        } catch (error) {
            console.error('Cannot restore the native wallpaper', error);
        }
    }

    prepareWindow(window) {
        if (window.get_window_type() !== Meta.WindowType.DESKTOP)
            window.set_type(Meta.WindowType.DESKTOP);
        if (!window.skip_taskbar)
            window.hide_from_window_list();
        if (!window.is_on_all_workspaces())
            window.stick();
    }

    attach(actor) {
        if (this._actor === actor || this._disabled)
            return;
        this._detach();
        this._actor = actor;
        const window = actor.get_meta_window();
        this.prepareWindow(window);

        // Mutter 51 can scan out a monitor-sized opaque surface even for a desktop
        // window. Keep the wallpaper composited without inhibiting other windows.
        this._composition = new Clutter.Actor({name: 'hqp-desktop-composition',
            visible: false, reactive: false});
        actor.add_child(this._composition);
        actor.connectObject('destroy', () => this._detach(), this);
        this._refresh = () => this._queue();
        window.connectObject('position-changed', this._refresh, this);
        global.workspace_manager.connectObject('active-workspace-changed', this._refresh, this);
        Main.overview.connectObject('showing', () => this._showOverview(),
            'hidden', () => {
                this._clearOverview();
                this._queue();
            }, this);
        Main.sessionMode.connectObject('updated', this._refresh, this);
        global.display.connectObject('window-created', (_display, w) => this._watch(w),
            'in-fullscreen-changed', this._refresh, 'notify::focus-window', () => {
                if (global.display.focus_window === window)
                    this._queue();
            }, this);
        for (const w of global.display.list_all_windows())
            this._watch(w);
        this._queue();
    }

    ready() {
        this._preview?.refresh();
        this._queue();
    }

    _showOverview(defer = false) {
        this._cover(true);
        if (this._preview)
            return;
        const view = Main.overview._overview?.controls?._workspacesDisplay?._getPrimaryView?.();
        if (!view)
            return;
        this._preview = new OverviewBackground(view, this._actor);
        if (defer)
            this._preview.refresh();
        else
            this._preview.capture();
    }

    _clearOverview() {
        this._preview?.destroy();
        this._preview = null;
    }

    _watch(w) {
        if (this._windows.has(w) || w === this._actor?.get_meta_window() ||
            w.get_window_type() !== Meta.WindowType.NORMAL)
            return;
        this._windows.add(w);
        w.connectObject('notify::maximized-horizontally', this._refresh,
            'notify::maximized-vertically', this._refresh,
            'notify::fullscreen', this._refresh, 'notify::minimized', this._refresh,
            'notify::mapped', this._refresh, 'workspace-changed', this._refresh,
            'unmanaged', () => {
                this._windows.delete(w);
                w.disconnectObject(this);
                this._queue();
            }, this);
        this._queue();
    }

    _queue() {
        if (this._idle || !this._actor)
            return;
        this._idle = GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
            this._idle = 0;
            this._sync();
            return GLib.SOURCE_REMOVE;
        });
    }

    _sync() {
        const monitor = Main.layoutManager.monitors[0];
        if (Main.overview.visible) {
            this._showOverview(true);
            return;
        }
        if (!monitor || !this._actor?.mapped)
            return;
        const window = this._actor.get_meta_window();
        if (global.display.focus_window === window) {
            const now = global.get_current_time();
            global.display.focus_default_window(now);
            if (global.display.focus_window === window)
                global.display.unset_input_focus(now);
        }
        const r = window.get_frame_rect();
        if (r.x !== monitor.x || r.y !== monitor.y ||
            r.width !== monitor.width || r.height !== monitor.height)
            window.move_resize_frame(false, monitor.x, monitor.y, monitor.width, monitor.height);
        const workspace = global.workspace_manager.get_active_workspace();
        let covered = Main.sessionMode.isLocked === true;
        if (!covered) {
            for (const w of this._windows) {
                if (!w.mapped || w.minimized || !w.located_on_workspace(workspace) ||
                    w.get_monitor() !== monitor.index || !w.showing_on_its_workspace())
                    continue;
                if (w.is_fullscreen() || (this.pauseMaximized && w.is_maximized())) {
                    covered = true;
                    break;
                }
            }
        }
        this._cover(covered);
    }

    _cover(value) {
        if (value === this._covered)
            return;
        this._covered = value;
        const args = new GLib.Variant('(sava{sv})',
            ['covered', [new GLib.Variant('b', value)], {}]);
        Gio.DBus.session.call(PLAYER, OBJECT, 'org.gtk.Actions', 'Activate', args, null,
            Gio.DBusCallFlags.NO_AUTO_START, 1500, null, (bus, result) => {
                try {
                    bus.call_finish(result);
                } catch (error) {
                    if (this._actor && this._covered === value)
                        console.warn('Cannot update wallpaper visibility', error);
                }
            });
    }

    _detach() {
        if (!this._actor)
            return;
        if (this._idle)
            GLib.source_remove(this._idle);
        this._idle = 0;
        for (const w of this._windows)
            w.disconnectObject(this);
        this._windows.clear();
        for (const source of [this._actor, this._actor.get_meta_window(), global.display,
            global.workspace_manager, Main.overview, Main.sessionMode])
            source?.disconnectObject(this);
        this._clearOverview();
        this._composition?.destroy();
        this._composition = null;
        this._actor = null;
        this._covered = false;
    }

    _stop() {
        if (!this._actor)
            return;
        const args = new GLib.Variant('(sava{sv})', ['detach', [], {}]);
        Gio.DBus.session.call(PLAYER, OBJECT, 'org.gtk.Actions', 'Activate', args, null,
            Gio.DBusCallFlags.NO_AUTO_START, 1500, null, null);
        this._detach();
    }

    destroy() {
        this._disabled = true;
        this._bridge.unexport();
        this._stop();
        global.window_manager.disconnectObject(this);
        Main.layoutManager.disconnectObject(this);
    }
}
