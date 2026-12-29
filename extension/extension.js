import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import St from 'gi://St';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Signals from 'resource:///org/gnome/shell/misc/signals.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {hidamariStill, WallpaperTextures} from './texture.js';

import {DesktopSession, OBJECT, PLAYER} from './desktop-session.js';

const PICKER_ID = 'wallpaper.picker';
const RECENT_IMAGES = 5;
const IMAGE_IDLE_MS = 4500;
const VIDEO_FADE_MS = 360;
const IMAGE_FADE_MS = 280;
const STARTUP_TIMEOUT_MS = 8000;

function playerMonitor(actor) {
    const w = actor.get_meta_window();
    return w?.get_window_type() === Meta.WindowType.DESKTOP &&
        w.get_gtk_application_id() === PLAYER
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
        this.desktop = new DesktopSession();
        this.ready = Gio.DBus.session.signal_subscribe(
            PLAYER, PLAYER, 'Ready', OBJECT, null, Gio.DBusSignalFlags.NONE, () => {
                this.desktop.ready();
                const cover = this.covers.get(0);
                if (!cover?.fromPlayer || cover.attached || cover.staticTarget)
                    return;
                const actor = global.get_window_actors().find(a =>
                    a.get_meta_window()?.get_gtk_application_id() === PLAYER);
                if (actor)
                    this.reveal(cover, actor);
            });
        this.request = Gio.DBus.session.signal_subscribe(
            PICKER_ID, PICKER_ID, null, '/wallpaper/picker',
            null, Gio.DBusSignalFlags.NONE, (_bus, _sender, _path, _iface, signal, args) => {
                if (signal !== 'VideoFade' && signal !== 'StaticFade')
                    return;
                this.clear();
                const [value] = args.deepUnpack();
                if (!value)
                    return;
                const target = signal === 'StaticFade' ? Gio.File.new_for_uri(value) : null;
                if (target)
                    this.rememberImage(target);
                if (St.Settings.get().enable_animations)
                    this.prepare(target);
                const cover = this.covers.get(0);
                if (target || cover)
                    this.textures.prepare(target, !!cover?.fromPlayer);
            });

        this.hiddenPickers = new Set();
        global.display.connectObject('window-created', (_, window) => this.watchWindow(window), this);
        for (const window of global.display.list_all_windows())
            this.watchWindow(window);
    }

    watchWindow(window) {
        if (window.get_window_type() !== Meta.WindowType.NORMAL)
            return;

        // On Wayland the GTK ID arrives after window-created, before the first map.
        if (!window.mapped && !window.get_gtk_application_id()) {
            const stop = () => window.disconnectObject(this);
            window.connectObject('notify::gtk-application-id', () => {
                stop();
                this.identifyWindow(window);
            }, 'notify::mapped', stop, 'unmanaged', stop, this);
            return;
        }
        this.identifyWindow(window);
    }

    identifyWindow(window) {
        const id = window.get_gtk_application_id();
        if (id === PLAYER) {
            this.desktop.prepareWindow(window);
            return;
        }
        if (id !== PICKER_ID || window.skip_taskbar)
            return;

        window.hide_from_window_list();
        this.hiddenPickers.add(window);
        window.connectObject('unmanaged', () => {
            this.hiddenPickers.delete(window);
            window.disconnectObject(this);
        }, this);
    }

    rememberImage(file) {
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
            if (!this.covers.size)
                this.textures.stopWatching();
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
            let content;
            if (player) {
                // The Wayland video lives in a subsurface above the empty GTK parent.
                content = player.paint_to_content(null);
                if (!content)
                    continue;
            } else {
                const {background, brightness, vignette, vignette_sharpness} = bg.content;
                content = new Meta.BackgroundContent({meta_display: global.display,
                    monitor: monitor.index, background, brightness, vignette, vignette_sharpness});
            }

            const {x, y, width, height} = monitor;
            const cover = new Clutter.Actor({content, x, y, width, height, reactive: false});
            cover.fromPlayer = !!player;
            cover.staticTarget = !!target;
            this.covers.set(monitor.index, cover);
            cover.connect('destroy', () => {
                if (cover.timer)
                    GLib.source_remove(cover.timer);
                cover.content = null;
                const pending = manager._newBackgroundActor?.content?.background;
                const outgoing = manager.backgroundActor?.content?.background?._file;
                if (!target && player && pending && hidamariStill(outgoing))
                    releaseTexture(pending, outgoing);
                if (this.covers.delete(monitor.index) && !this.covers.size)
                    this.clear();
            });
            this.watchBackground(manager, cover, target, player);
            if (player && !target) {
                cover.set_position(0, 0);
                player.insert_child_at_index(cover, 1);
            } else {
                bg.get_parent().insert_child_above(cover, bg);
            }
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
            if (player && hidamariStill(outgoing))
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
        if (cover.get_parent() !== actor) {
            cover.get_parent().remove_child(cover);
            cover.set_position(0, 0);
            actor.insert_child_at_index(cover, 1);
        }
        const fade = () => {
            actor.disconnectObject(cover);
            if (cover.timer)
                GLib.source_remove(cover.timer);
            cover.timer = 0;
            // Exclude the first buffer upload and color setup from the fade.
            let paints = 0;
            global.stage.connectObject('after-paint', () => {
                if (++paints < 2) {
                    cover.queue_redraw();
                    return;
                }
                global.stage.disconnectObject(cover);
                this.fade(cover, VIDEO_FADE_MS);
            }, cover);
            cover.queue_redraw();
        };
        if (cover.fromPlayer) {
            actor.connectObject('damaged', fade, cover);
            // Covered desktops may already be paused at the first decoded frame.
            cover.timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 150, () => {
                cover.timer = 0;
                fade();
                return GLib.SOURCE_REMOVE;
            });
            return;
        }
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
        this.textures.stopWatching();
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
        Gio.DBus.session.signal_unsubscribe(this.ready);
        if (this.trimId)
            GLib.source_remove(this.trimId);
        this.images.clear();
        this.clear();
        this.textures.destroy();
        this.desktop.destroy();
        this.desktop = null;
    }
}
