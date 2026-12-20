import Gio from 'gi://Gio';
import Gly from 'gi://Gly';
import GioUnix from 'gi://GioUnix';
import System from 'system';

const F = Gly.MemoryFormatSelection;
const FORMATS = F.B8G8R8A8_PREMULTIPLIED | F.A8R8G8B8_PREMULTIPLIED | F.R8G8B8A8_PREMULTIPLIED |
    F.B8G8R8A8 | F.A8R8G8B8 | F.R8G8B8A8 | F.A8B8G8R8 | F.R8G8B8 | F.B8G8R8 |
    F.R16G16B16A16_PREMULTIPLIED | F.R16G16B16A16 | F.R16G16B16A16_FLOAT |
    F.R32G32B32A32_FLOAT_PREMULTIPLIED | F.R32G32B32A32_FLOAT;

const file = Gio.File.new_for_path(ARGV[0]);
const loader = Gly.Loader.new_for_stream(file.read(null));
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

const output = GioUnix.OutputStream.new(1, false);
const header = new DataView(new ArrayBuffer(12));
header.setUint32(0, width, true);
header.setUint32(4, height, true);
header.setUint32(8, stride, true);
output.write_all(new Uint8Array(header.buffer), null);
const source = Gio.MemoryInputStream.new_from_bytes(data);
output.splice(source, Gio.OutputStreamSpliceFlags.NONE, null);
