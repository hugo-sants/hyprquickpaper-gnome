import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import St from 'gi://St';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Signals from 'resource:///org/gnome/shell/misc/signals.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {WallpaperTextures} from './texture.js';

const PICKER_ID = 'wallpaper.picker';
const HIDAMARI = 'io.github.jeffshee.Hidamari';
const SERVER_IDLE_MS = 10000;
const RECENT_IMAGES = 5;
const IMAGE_IDLE_MS = 4500;
const VIDEO_FADE_MS = 360;
const IMAGE_FADE_MS = 280;
const STARTUP_TIMEOUT_MS = 8000;

function playerMonitor(actor) {
    const w = actor.get_meta_window();
    return w?.get_window_type() === Meta.WindowType.DESKTOP &&
        w.get_gtk_application_id() === `${HIDAMARI}.player`
        ? w.get_monitor() : -1;
}

// Shell 51's texture cache is private. Use its own invalidation handler
// on an isolated emitter so no real watcher or desktop reload is triggered.
function releaseTexture(background, file) {
    if (typeof background?._watchFile !== 'function' || background._file?.equal(file))
        return;
    const cache = new Signals.EventEmitter();
    cache.monitorFile = () => {};
    try {
        background._watchFile.call({_cache: cache, _fileWatches: {}, _emitChangedSignal() {}}, file);
        cache.emit('file-changed', file);
    } catch (error) {
        console.warn('HyprQuickPaper could not release a wallpaper texture', error);
    }
}

export default class WallpaperFade extends Extension {
    enable() {
        this.covers = new Map();
        this.images = new Map();
        this.textures = new WallpaperTextures(this.path);
        this.trimId = 0;
        this.server = null;
        this.idleCheck = null;
        this.request = Gio.DBus.session.signal_subscribe(
            PICKER_ID, PICKER_ID, null, '/wallpaper/picker',
            null, Gio.DBusSignalFlags.NONE, (_bus, _sender, _path, _iface, signal, args) => {
                if (signal === 'HidamariServer') {
                    this.serverChanged(...args.deepUnpack());
                    return;
                }
                if (signal === 'VideoFade')
                    this.cancelIdleCheck();
                if (signal !== 'VideoFade' && signal !== 'StaticFade')
                    return;
                this.clear();
                this.textures.stopWatching();
                const [value] = args.deepUnpack();
                if (!value)
                    return;
                const target = signal === 'StaticFade' ? Gio.File.new_for_uri(value) : null;
                if (target)
                    this.rememberImage(target);
                if (St.Settings.get().enable_animations)
                    this.prepare(target);
            });

        this.hiddenPickers = new Set();
        global.display.connectObject('window-created', (_, window) => this.watchPicker(window), this);
        for (const window of global.display.list_all_windows())
            this.watchPicker(window);
    }

    watchPicker(window) {
        if (window.get_window_type() !== Meta.WindowType.NORMAL)
            return;

        // On Wayland the GTK ID arrives after window-created, before the first map.
        if (!window.mapped && !window.get_gtk_application_id()) {
            const stop = () => window.disconnectObject(this);
            window.connectObject('notify::gtk-application-id', () => {
                stop();
                this.hidePicker(window);
            }, 'notify::mapped', stop, 'unmanaged', stop, this);
            return;
        }
        this.hidePicker(window);
    }

    hidePicker(window) {
        if (window.get_gtk_application_id() !== PICKER_ID || window.skip_taskbar)
            return;

        window.hide_from_window_list();
        this.hiddenPickers.add(window);
        window.connectObject('unmanaged', () => {
            this.hiddenPickers.delete(window);
            window.disconnectObject(this);
        }, this);
    }

    rememberImage(file) {
        this.textures.prepare(file);
        const uri = file.get_uri();
        this.images.delete(uri);
        this.images.set(uri, file);
        this.trimImages(RECENT_IMAGES);
        if (this.trimId)
            GLib.source_remove(this.trimId);
        let trimmed = false;
        this.trimId = GLib.timeout_add(GLib.PRIORITY_LOW, IMAGE_IDLE_MS / 2, () => {
            // Retired framebuffers become reusable on a later paint, including
            // when an otherwise idle desktop has stopped requesting frames.
            Main.layoutManager._bgManagers?.[0]?.backgroundActor?.queue_redraw();
            if (!trimmed) {
                trimmed = true;
                return GLib.SOURCE_CONTINUE;
            }
            this.trimId = 0;
            this.trimImages(1);
            this.textures.trim();
            return GLib.SOURCE_REMOVE;
        });
    }

    trimImages(keep) {
        const background = Main.layoutManager._bgManagers?.[0]?.backgroundActor?.content?.background;
        for (const [uri, file] of this.images) {
            if (this.images.size <= keep)
                break;
            this.images.delete(uri);
            releaseTexture(background, file);
        }
    }

    cancelIdleCheck() {
        if (this.idleCheck?.timer)
            GLib.source_remove(this.idleCheck.timer);
        this.idleCheck = null;
    }

    serverChanged(owner, started) {
        if (!Gio.dbus_is_unique_name(owner))
            return;
        if (started) {
            this.cancelIdleCheck();
            this.server = owner;
        } else if (owner === this.server) {
            this.cancelIdleCheck();
            const check = {};
            this.idleCheck = check;
            check.timer = GLib.timeout_add(GLib.PRIORITY_LOW, SERVER_IDLE_MS, () => {
                check.timer = 0;
                this.stopIdleServer(owner, check);
                return GLib.SOURCE_REMOVE;
            });
        }
    }

    stopIdleServer(owner, check) {
        const flags = Gio.DBusCallFlags.NO_AUTO_START;
        Gio.DBus.session.call('org.freedesktop.DBus', '/org/freedesktop/DBus',
            'org.freedesktop.DBus', 'ListNames', null, null, flags, 1000, null, (bus, result) => {
                let names;
                try {
                    [names] = bus.call_finish(result).deepUnpack();
                } catch {
                    return;
                }
                if (this.idleCheck !== check)
                    return;
                this.idleCheck = null;
                if (!names.includes(owner) || names.includes(`${HIDAMARI}.player`) ||
                    names.includes(`${HIDAMARI}.gui`))
                    return;
                // Address the original unique owner, never a replacement server.
                bus.call(owner, '/io/github/jeffshee/Hidamari/server',
                    'io.github.jeffshee.hidamari.server', 'quit',
                    null, null, flags, 1000, null, null);
                this.server = null;
            });
    }

    prepare(target) {
        this.expiry = GLib.timeout_add(GLib.PRIORITY_DEFAULT, STARTUP_TIMEOUT_MS, () => {
            this.expiry = 0;
            this.clear();
            return GLib.SOURCE_REMOVE;
        });
        Main.layoutManager.connectObject('monitors-changed', () => this.clear(), this);
        if (!target) {
            global.window_manager.connectObject('map', (_wm, actor) => {
                const cover = this.covers.get(playerMonitor(actor));
                if (cover && !cover.attached)
                    this.reveal(cover, actor);
            }, this);
        }

        const actors = global.get_window_actors();
        for (const monitor of Main.layoutManager.monitors) {
            const player = actors.find(a => playerMonitor(a) === monitor.index);
            const manager = Main.layoutManager._bgManagers[monitor.index];
            const bg = manager?.backgroundActor;
            if (!bg)
                continue;
            if (target && !player && bg.content.background._file?.equal(target))
                continue;
            const texture = player?.get_texture()?.get_texture();
            let content;
            if (player) {
                if (texture?.get_n_planes() !== 1)
                    continue;
                content = Clutter.TextureContent.new_from_texture(texture.get_plane(0), null);
            } else {
                const {background, brightness, vignette, vignette_sharpness} = bg.content;
                content = new Meta.BackgroundContent({meta_display: global.display,
                    monitor: monitor.index, background, brightness, vignette, vignette_sharpness});
            }

            const {x, y, width, height} = monitor;
            const cover = new Clutter.Actor({content, x, y, width, height, reactive: false});
            this.covers.set(monitor.index, cover);
            cover.connect('destroy', () => {
                if (cover.timer)
                    GLib.source_remove(cover.timer);
                cover.content = null;
                if (this.covers.delete(monitor.index) && !this.covers.size)
                    this.clear();
            });
            this.watchBackground(manager, cover, target, player);
            bg.get_parent().insert_child_above(cover, bg);
        }
        if (!this.covers.size)
            this.clear();
    }

    watchBackground(manager, cover, target, player) {
        let previous = manager.backgroundActor;
        const matches = () => manager.backgroundActor.content.background._file?.equal(target);
        let waitingForPlayer = !!player;
        const revealImage = () => {
            if (waitingForPlayer || !matches())
                return;
            manager.disconnectObject(cover);
            // Let the first paint finish uploading the image before starting the clock.
            global.stage.connectObject('after-paint', () => {
                global.stage.disconnectObject(cover);
                this.fade(cover, IMAGE_FADE_MS);
            }, cover);
            cover.queue_redraw();
        };

        if (target && player) {
            player.get_meta_window().connectObject('unmanaging', () => {
                waitingForPlayer = false;
                revealImage();
            }, cover);
        } else if (target) {
            cover.hide();
        }

        // Hidamari can restore an intermediate background when its window closes.
        manager.connectObject('changed', () => {
            if (target && !player && !matches()) {
                cover.destroy();
                return;
            }
            const retired = previous.content?.background;
            const outgoing = retired?._file;
            if (outgoing && retired._cancellable?.is_cancelled() && !retired._animation &&
                Main.layoutManager.monitors.length === 1) {
                // The video cover can outlive Shell's outgoing actor.
                let users = cover.content?.background === retired ? 2 : 1;
                const release = () => {
                    if (--users === 0)
                        retired.set_texture(null, retired._style, null);
                };
                previous.connect('destroy', release);
                if (users === 2)
                    cover.connect('destroy', release);
            }
            if (player && outgoing?.get_parent()?.get_basename() === 'hidamari' &&
                /^static-[0-9]{6}\.png$/.test(outgoing.get_basename()))
                releaseTexture(manager.backgroundActor.content.background, outgoing);
            previous.hide();
            previous = manager.backgroundActor;
            cover.show();
            if (target)
                revealImage();
        }, cover);
    }

    fade(cover, duration) {
        cover.ease({opacity: 0, duration, mode: Clutter.AnimationMode.EASE_IN_OUT_QUAD,
            onComplete: () => cover.destroy()});
    }

    reveal(cover, actor) {
        cover.attached = true;
        cover.get_parent().remove_child(cover);
        cover.set_position(0, 0);
        // Above the video surface, below desktop widgets.
        actor.insert_child_at_index(cover, 1);
        const fade = () => {
            actor.disconnectObject(cover);
            if (cover.timer)
                GLib.source_remove(cover.timer);
            cover.timer = 0;
            this.fade(cover, VIDEO_FADE_MS);
        };
        // GTK may draw an empty window before VLC submits the first video frame.
        actor.connectObject('first-frame', () => {
            let updates = 0;
            actor.connectObject('damaged', () => {
                if (++updates === 2)
                    fade();
            }, cover);
            cover.timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 320, () => {
                cover.timer = 0;
                fade();
                return GLib.SOURCE_REMOVE;
            });
        }, cover);
    }

    clear() {
        Main.layoutManager.disconnectObject(this);
        global.window_manager.disconnectObject(this);
        if (this.expiry)
            GLib.source_remove(this.expiry);
        this.expiry = 0;
        const covers = [...this.covers.values()];
        this.covers.clear();
        for (const cover of covers)
            cover.destroy();
    }

    disable() {
        global.display.disconnectObject(this);
        for (const window of global.display.list_all_windows())
            window.disconnectObject(this);
        for (const window of this.hiddenPickers)
            window.show_in_window_list();
        this.hiddenPickers.clear();

        Gio.DBus.session.signal_unsubscribe(this.request);
        if (this.trimId)
            GLib.source_remove(this.trimId);
        this.images.clear();
        this.textures.destroy();
        this.cancelIdleCheck();
        this.server = null;
        this.clear();
    }
}
