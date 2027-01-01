import Clutter from 'gi://Clutter';
import GDesktopEnums from 'gi://GDesktopEnums';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

// Ready can precede the first surface commit when the desktop is hidden.
const HIDDEN_COMMIT_MS = 80;

export class OverviewBackground {
    constructor(view, actor) {
        this._view = view;
        this._actor = actor;
        this._originals = new Map();
        this._background = Meta.Background.new(global.display);
        view.connectObject('child-added', (_view, workspace) => this._workspace(workspace),
            'destroy', () => {
                this._view = null;
            }, this);
    }

    refresh() {
        if (!this._view)
            return;
        this._cancel();
        this._timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT_IDLE, HIDDEN_COMMIT_MS, () => {
            this._timer = 0;
            if (!this._view)
                return GLib.SOURCE_REMOVE;
            // Mutter skips layout for hidden windows. On startup the whole
            // window needs a layout pass, then only the new video subsurface.
            const source = this._originals.size
                ? this._actor.get_first_child()?.get_last_child()
                : this._actor;
            if (!source || source.has_allocation()) {
                this.capture();
                return GLib.SOURCE_REMOVE;
            }
            const clone = new Clutter.Clone({source, opacity: 0, reactive: false});
            this._clone = clone;
            Main.uiGroup.insert_child_at_index(clone, 0);
            global.stage.connectObject('after-paint', () => {
                try {
                    this.capture();
                } finally {
                    clone.destroy();
                    this._clone = null;
                }
            }, clone);
            global.stage.queue_redraw();
            return GLib.SOURCE_REMOVE;
        });
    }

    _cancel() {
        if (this._timer)
            GLib.source_remove(this._timer);
        this._timer = 0;
        this._clone?.destroy();
        this._clone = null;
    }

    capture() {
        if (!this._view)
            return;
        // The outgoing wallpaper may still be fading above the video surface.
        const cover = this._actor.get_children().find(child =>
            child.staticTarget === false && child.visible);
        try {
            cover?.hide();
            const texture = this._actor.paint_to_content(null)?.get_texture();
            if (!texture)
                return;
            this._background.set_texture(texture, GDesktopEnums.BackgroundStyle.ZOOM, null);
        } catch (error) {
            console.warn('Cannot display video frame in overview', error);
            return;
        } finally {
            cover?.show();
        }
        for (const workspace of this._view.get_children())
            this._workspace(workspace);

        // Blur My Shell draws the overview backdrop from a separate source.
        for (const child of Main.uiGroup.get_children()) {
            if (child.name === 'bms-shared-backgrounds')
                this._backdrop(child);
        }
    }

    _backdrop(actor) {
        if (actor instanceof Meta.BackgroundActor)
            this._replace(actor.content);
        else
            actor.get_children().forEach(child => this._backdrop(child));
    }

    _workspace(workspace) {
        this._replace(workspace._background?._bgManager?.backgroundActor?.content);
    }

    _replace(content) {
        if (!content?.background || content.background === this._background)
            return;
        this._originals.set(content, content.background);
        content.background = this._background;
    }

    destroy() {
        this._cancel();
        this._view?.disconnectObject(this);
        for (const [content, original] of this._originals) {
            if (content.background === this._background)
                content.background = original;
        }
        this._originals.clear();
        this._background.set_texture(null, GDesktopEnums.BackgroundStyle.ZOOM, null);
    }
}
