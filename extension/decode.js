import GLib from 'gi://GLib';
import Gio from 'gi://Gio';
import Gly from 'gi://Gly';
import GioUnix from 'gi://GioUnix';
import System from 'system';

const F = Gly.MemoryFormatSelection;
const FORMATS = F.B8G8R8A8_PREMULTIPLIED | F.A8R8G8B8_PREMULTIPLIED | F.R8G8B8A8_PREMULTIPLIED |
    F.B8G8R8A8 | F.A8R8G8B8 | F.R8G8B8A8 | F.A8B8G8R8 | F.R8G8B8 | F.B8G8R8 |
    F.R16G16B16A16_PREMULTIPLIED | F.R16G16B16A16 | F.R16G16B16A16_FLOAT |
    F.R32G32B32A32_FLOAT_PREMULTIPLIED | F.R32G32B32A32_FLOAT;

// Only cache large, immutable RGB frames. The Shell still builds its own mipmap.
const CACHE_BYTES = 256 * 1024 * 1024;
const CACHE_MIN = 32 * 1024 * 1024;
const directory = Gio.File.new_for_path(GLib.build_filenamev([GLib.get_user_cache_dir(),
    'hyprquickpaper', 'backgrounds']));

function cacheFile(file) {
    const info = file.query_info('etag::value,standard::size,unix::inode,time::changed,time::changed-usec',
        Gio.FileQueryInfoFlags.NONE, null);
    const etag = info.get_etag();
    if (!etag)
        return null;
    const identity = [file.get_path(), etag, info.get_size(), info.get_attribute_as_string('unix::inode'),
        info.get_attribute_as_string('time::changed'), info.get_attribute_as_string('time::changed-usec')];
    const key = GLib.compute_checksum_for_string(GLib.ChecksumType.SHA256, JSON.stringify(identity), -1);
    return directory.get_child(key + '.rgb');
}

function restore(cached, output) {
    const stream = cached.read(null);
    const size = stream.query_info('standard::size', null).get_size();
    if (size < CACHE_MIN || size > CACHE_BYTES / 2)
        return;
    const header = stream.read_bytes(12, null).get_data();
    const view = new DataView(header.buffer, header.byteOffset, header.byteLength);
    const width = view.getUint32(0, true);
    const height = view.getUint32(4, true);
    const stride = view.getUint32(8, true);
    if (!width || !height || width > 8192 || height > 8192 ||
        stride < width * 3 || stride > width * 3 + 64 || size !== stride * height + 12)
        return;
    try {
        output.write_all(header, null);
        output.splice(stream, Gio.OutputStreamSpliceFlags.CLOSE_SOURCE, null);
    } catch {
        // Never append a second image to a partially delivered frame.
        System.exit(1);
    }
    System.exit(0);
}

function remember(file, cached, header, data) {
    const size = data.get_size() + 12;
    if (size < CACHE_MIN || size > CACHE_BYTES / 2 || !cacheFile(file).equal(cached))
        return;
    GLib.mkdir_with_parents(directory.get_path(), 0o700);
    const fs = directory.query_filesystem_info('filesystem::free,filesystem::type', null);
    if (['tmpfs', 'ramfs'].includes(fs.get_attribute_string('filesystem::type')) ||
        fs.get_attribute_uint64('filesystem::free') < CACHE_BYTES * 4)
        return;
    const files = directory.enumerate_children('standard::name,standard::size,time::modified',
        Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, null);
    const entries = [];
    for (let info; (info = files.next_file(null));) {
        if (info.get_name() !== cached.get_basename() && /^[0-9a-f]{64}\.rgb$/.test(info.get_name()))
            entries.push(info);
    }
    files.close(null);
    let bytes = size;
    for (const entry of entries.sort((a, b) => b.get_attribute_uint64('time::modified') -
        a.get_attribute_uint64('time::modified'))) {
        bytes += entry.get_size();
        if (bytes > CACHE_BYTES)
            directory.get_child(entry.get_name()).delete(null);
    }
    const stream = cached.replace(null, false, Gio.FileCreateFlags.PRIVATE | Gio.FileCreateFlags.REPLACE_DESTINATION, null);
    stream.write_all(header, null);
    stream.splice(Gio.MemoryInputStream.new_from_bytes(data), Gio.OutputStreamSpliceFlags.CLOSE_TARGET, null);
}

const output = GioUnix.OutputStream.new(1, false);
const file = Gio.File.new_for_path(ARGV[0]);
const input = file.read(null);
let cached;
try {
    if (file.get_parent().get_basename() !== 'hidamari' ||
        !/^static-[0-9]{6}\.png$/.test(file.get_basename()))
        cached = cacheFile(file);
    if (cached)
        restore(cached, output);
} catch {
    // Decoding the original remains the fallback for missing or unreadable cache files.
}

const loader = Gly.Loader.new_for_stream(input);
loader.set_accepted_memory_formats(FORMATS);
const frame = loader.load().next_frame();
if (frame.get_color_cicp() || frame.get_memory_format() !== Gly.MemoryFormat.R8G8B8)
    System.exit(1);

const width = frame.get_width();
const height = frame.get_height();
const stride = frame.get_stride();
const data = frame.get_buf_bytes();
if (data.get_size() !== stride * height)
    System.exit(1);

const header = new DataView(new ArrayBuffer(12));
header.setUint32(0, width, true);
header.setUint32(4, height, true);
header.setUint32(8, stride, true);
output.write_all(new Uint8Array(header.buffer), null);
const source = Gio.MemoryInputStream.new_from_bytes(data);
output.splice(source, Gio.OutputStreamSpliceFlags.NONE, null);

if (cached) {
    try {
        remember(file, cached, new Uint8Array(header.buffer), data);
    } catch {
        // The image has already been delivered.
    }
}
