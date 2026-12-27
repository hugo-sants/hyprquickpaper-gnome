import Cogl from 'gi://Cogl';
import GDesktopEnums from 'gi://GDesktopEnums';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const ROWS = 64;
const MAX_SIDE = 8192;
const REUSE_BYTES = 32 * 1024 * 1024;

export function hidamariStill(file) {
    return file?.get_parent()?.get_basename() === 'hidamari' &&
        /^static-[0-9]{6}\.png$/.test(file.get_basename());
}

function supportedImage(file) {
    return /\.(jpe?g|png)$/i.test(file.get_path() ?? '');
}

function screen() {
    if (Main.layoutManager.monitors.length !== 1 || global.display.get_monitor_scale(0) !== 1)
        return null;
    return Main.layoutManager.monitors[0];
}

// Mutter 51 clamps zoom sampling to this mip level. Odd boundaries would
// change the driver's filter footprint when generating it in strips.
function mipLevel(width, height, monitor) {
    if (!monitor || !width || !height || width > MAX_SIDE || height > MAX_SIDE)
        return 0;
    const ratio = Math.min(width / monitor.width, height / monitor.height);
    const level = Math.floor(Math.log2(ratio));
    const factor = 2 ** level;
    return level > 0 && factor <= ROWS && !(width % factor || height % factor) ? level : 0;
}

// Read only the image header. On Glycin-backed systems a pixbuf size
// query can already decode the entire file.
async function largeImage(file, monitor, job) {
    const stream = await file.read_async(GLib.PRIORITY_DEFAULT, job);
    try {
        const bytes = await new Promise((resolve, reject) => {
            stream.read_bytes_async(65536, GLib.PRIORITY_DEFAULT, job, (source, result) => {
                try {
                    resolve(source.read_bytes_finish(result));
                } catch (error) {
                    reject(error);
                }
            });
        });
        const data = new DataView(bytes.get_data().buffer);
        if (data.byteLength < 26)
            return false;
        if (data.getUint32(0) === 0x89504e47)
            return data.getUint8(24) === 8 && data.getUint8(25) === 2 &&
                mipLevel(data.getUint32(16), data.getUint32(20), monitor) > 0;
        if (data.getUint16(0) !== 0xffd8)
            return false;
        let pos = 2;
        while (pos + 9 <= data.byteLength && data.getUint8(pos) === 0xff) {
            const marker = data.getUint8(pos + 1);
            const length = data.getUint16(pos + 2);
            if (marker >= 0xc0 && marker <= 0xc2)
                return mipLevel(data.getUint16(pos + 7), data.getUint16(pos + 5), monitor) > 0;
            if (length < 2 || marker === 0xda)
                break;
            pos += length + 2;
        }
        return false;
    } finally {
        stream.close(null);
    }
}

async function readBlock(stream, size, cancellable) {
    stream.set_buffer_size(size);
    while (stream.get_available() < size) {
        const count = await new Promise((resolve, reject) => {
            stream.fill_async(-1, GLib.PRIORITY_DEFAULT, cancellable, (source, result) => {
                try {
                    resolve(source.fill_finish(result));
                } catch (error) {
                    reject(error);
                }
            });
        });
        if (!count)
            throw new Error('Incomplete image');
    }
    const bytes = stream.peek_buffer();
    stream.skip(size, null);
    return bytes;
}

function rgbTexture(context, width, height, mipmap) {
    const texture = Cogl.Texture2D.new_with_size(context, width, height);
    texture.set_components(Cogl.TextureComponents.RGB);
    texture.set_auto_mipmap(mipmap);
    texture.allocate();
    return texture;
}

function scratchBuffer(context) {
    const strip = rgbTexture(context, MAX_SIDE, ROWS, true);
    const pipeline = Cogl.Pipeline.new(context);
    pipeline.set_layer_texture(0, strip);
    pipeline.set_layer_wrap_mode(0, Cogl.PipelineWrapMode.CLAMP_TO_EDGE);
    pipeline.set_layer_filters(0, Cogl.PipelineFilter.NEAREST_MIPMAP_NEAREST,
        Cogl.PipelineFilter.NEAREST);
    return {strip, pipeline};
}

export class WallpaperTextures {
    constructor(path) {
        this.decoder = GLib.build_filenamev([path, 'decode.js']);
        this.recent = new Map();
        Main.layoutManager.connectObject('monitors-changed', () => this.reset(), this);
    }

    stopWatching() {
        this.resume?.();
        this.resume = null;
        if (this.pending) {
            this.pending.background.disconnect(this.pending.id);
            this.pending = null;
        }
    }

    trim() {
        this.recent.clear();
        this.scratch = null;
    }

    reset() {
        this.stopWatching();
        this.job?.cancel();
        this.trim();
        const background = this.scaled?.deref();
        this.scaled = null;
        if (background && !background._cancellable.is_cancelled())
            background._emitChangedSignal();
    }

    destroy() {
        Main.layoutManager.disconnectObject(this);
        this.reset();
    }

    prepare(file, switchingVideo = false) {
        if (!screen() || (file && !switchingVideo && !supportedImage(file)))
            return;
        const manager = Main.layoutManager._bgManagers?.[0];
        const background = (manager?._newBackgroundActor ?? manager?.backgroundActor)?.content?.background;
        if (!background || (file && background._file?.equal(file) && !switchingVideo))
            return;
        this.watch(manager, background, file, switchingVideo);
    }

    watch(manager, background, file, switchingVideo) {
        const id = background.connect('bg-changed', () => {
            background.disconnect(id);
            this.pending = null;
            this.resume = null;
            const next = manager._newBackgroundActor?.content?.background;
            if (!next?._file || next._style !== GDesktopEnums.BackgroundStyle.ZOOM ||
                typeof next._loadImage !== 'function' || typeof next._watchFile !== 'function' ||
                typeof next._setLoaded !== 'function' || !next._cancellable || typeof next._emitChangedSignal !== 'function')
                return;
            const native = next._loadImage;
            const same = background._file?.equal(next._file);
            const matches = file ? next._file.equal(file) : !same && hidamariStill(next._file);
            if (!matches) {
                if (file && !switchingVideo)
                    return;

                // Hidamari restores the previous image before installing its next
                // still. Keep the cover until the actual target is ready.
                this.watch(manager, next, file, switchingVideo);
                if (switchingVideo || same)
                    this.defer(next, native);
                return;
            }
            if (file && !supportedImage(file))
                return;
            const expected = file ?? next._file;
            const load = async target => {
                if (next._cancellable.is_cancelled())
                    return;
                const job = new Gio.Cancellable();
                this.job = job;
                try {
                    if (target.equal(expected) && await this.load(next, target, job))
                        return;
                } catch {
                    // Unsupported frames, I/O failures and unavailable helpers use Shell's loader.
                } finally {
                    if (this.job === job)
                        this.job = null;
                }
                if (!next._cancellable.is_cancelled())
                    await native.call(next, target);
            };

            // Video covers this still. Avoid uploading it during the visible fade.
            if (!file) {
                this.defer(next, load);
            } else {
                next._loadImage = target => {
                    delete next._loadImage;
                    return load(target);
                };
            }
        });
        this.pending = {background, id};
    }

    defer(background, load) {
        let deferred = null;
        this.resume = () => {
            delete background._loadImage;
            if (!background._cancellable.is_cancelled() && deferred)
                load.call(background, deferred);
        };
        background._loadImage = target => { deferred = target; };
    }

    async load(background, file, job) {
        const cancelId = background._cancellable.connect(() => job.cancel());
        try {
            const path = file.get_path();
            const monitor = screen();
            const info = await file.query_info_async('etag::value', Gio.FileQueryInfoFlags.NONE,
                GLib.PRIORITY_DEFAULT, job);
            const etag = info.get_etag();
            let entry = this.recent.get(path);
            if (!etag || entry?.etag !== etag) {
                if (!await largeImage(file, monitor, job))
                    return false;
                entry = await this.decode(path, monitor, job);
            }
            if (!entry || job.is_cancelled() || background._cancellable.is_cancelled())
                return false;

            background._watchFile(file);
            background.set_texture(entry.texture, background._style, null);
            this.scaled = new WeakRef(background);
            background._setLoaded();
            if (hidamariStill(file)) {
                this.scratch = null;
            } else if (etag) {
                this.recent.delete(path);
                this.recent.set(path, {...entry, etag});
                let bytes = 0;
                for (const [key, value] of [...this.recent].reverse()) {
                    bytes += value.bytes;
                    if (bytes > REUSE_BYTES)
                        this.recent.delete(key);
                }
            }
            return true;
        } finally {
            if (cancelId)
                background._cancellable.disconnect(cancelId);
        }
    }

    async decode(path, monitor, job) {
        const process = Gio.Subprocess.new(['gjs', '-m', this.decoder, path],
            Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE);
        const stream = Gio.BufferedInputStream.new_sized(process.get_stdout_pipe(), 12);
        let timeout = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 7500, () => {
            timeout = 0;
            job.cancel();
            return GLib.SOURCE_REMOVE;
        });
        let finished = false;
        try {
            const header = new DataView((await readBlock(stream, 12, job)).buffer);
            const width = header.getUint32(0, true);
            const height = header.getUint32(4, true);
            const stride = header.getUint32(8, true);
            const level = mipLevel(width, height, monitor);
            if (!level || stride < width * 3 || stride > width * 3 + 64)
                return null;

            // Generate only the level sampled by Mutter, using the same GPU
            // mipmap filter. No full-size GPU texture or CPU resampling.
            const factor = 2 ** level;
            const context = global.stage.context.get_backend().get_cogl_context();
            const texture = rgbTexture(context, width / factor, height / factor, false);
            const output = Cogl.Offscreen.new_with_texture(texture);
            output.allocate();
            output.orthographic(0, 0, width / factor, height / factor, -1, 1);
            this.scratch ??= scratchBuffer(context);
            const {strip, pipeline} = this.scratch;
            pipeline.set_layer_max_mipmap_level(0, level);
            for (let y = 0; y < height; y += ROWS) {
                const n = Math.min(ROWS, height - y);
                const pixels = await readBlock(stream, n * stride, job);
                if (!strip.set_region(0, 0, 0, 0, width, n, width, n,
                    Cogl.PixelFormat.RGB_888, stride, pixels))
                    return null;
                pixels.buffer.transfer(0);
                output.draw_textured_rectangle(pipeline, 0, y / factor, width / factor,
                    (y + n) / factor, 0, 0, width / MAX_SIDE, n / ROWS);
                output.flush();
            }
            finished = true;
            return {texture, bytes: width * height * 4 / (factor * factor)};
        } finally {
            if (timeout)
                GLib.source_remove(timeout);
            stream.close(null);
            if (!finished && process.get_identifier())
                process.force_exit();
        }
    }
}
