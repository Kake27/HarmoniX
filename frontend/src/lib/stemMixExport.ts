/** Encode the current stem gains into a stereo, 16-bit PCM WAV.
 * Decoded Web Audio buffers share a sample rate; mono stems are duplicated
 * to stereo. Render only their common playable duration.
 */
interface MixInput {
  buffer: AudioBuffer;
  gain: number;
}

const CHANNELS = 2;
const SAMPLE_BYTES = 2;
const BLOCK_FRAMES = 65_536;

export async function createStemMixWav(
  inputs: readonly MixInput[],
  signal?: AbortSignal,
): Promise<Blob> {
  if (!inputs.length) throw new Error("No separated audio is available.");
  signal?.throwIfAborted();

  const sampleRate = inputs[0].buffer.sampleRate;
  const frames = Math.min(...inputs.map(({ buffer }) => buffer.length));
  if (!Number.isInteger(sampleRate) || sampleRate <= 0 || !Number.isInteger(frames) || frames <= 0 ||
      inputs.some(({ buffer }) => buffer.sampleRate !== sampleRate ||
        buffer.numberOfChannels < 1 || buffer.numberOfChannels > 2)) {
    throw new Error("The separated audio format could not be exported.");
  }

  const dataBytes = frames * CHANNELS * SAMPLE_BYTES;
  if (dataBytes > 0xffffffff - 36) {
    throw new Error("This mix is too large to export as a WAV file.");
  }

  const header = new ArrayBuffer(44);
  const view = new DataView(header);
  const writeTag = (offset: number, tag: string) => {
    for (let i = 0; i < tag.length; i++) view.setUint8(offset + i, tag.charCodeAt(i));
  };
  writeTag(0, "RIFF");
  view.setUint32(4, 36 + dataBytes, true);
  writeTag(8, "WAVE");
  writeTag(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, CHANNELS, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * CHANNELS * SAMPLE_BYTES, true);
  view.setUint16(32, CHANNELS * SAMPLE_BYTES, true);
  view.setUint16(34, SAMPLE_BYTES * 8, true);
  writeTag(36, "data");
  view.setUint32(40, dataBytes, true);

  // Capture gains at export time. Use the existing buffers rather than copying
  // or downloading each stem again. Only allocate one block of output at a time.
  const sources = inputs.filter(({ gain }) => gain > 0).map(({ buffer, gain }) => ({
    left: buffer.getChannelData(0),
    right: buffer.getChannelData(buffer.numberOfChannels === 1 ? 0 : 1),
    gain: Math.min(gain, 1),
  }));
  const blocks: BlobPart[] = [header];
  const toPcm = (sample: number) => {
    const clamped = Math.max(-1, Math.min(1, sample));
    return Math.round(clamped < 0 ? clamped * 32768 : clamped * 32767);
  };

  for (let offset = 0; offset < frames; offset += BLOCK_FRAMES) {
    signal?.throwIfAborted();
    const count = Math.min(BLOCK_FRAMES, frames - offset);
    const block = new ArrayBuffer(count * CHANNELS * SAMPLE_BYTES);
    const pcm = new DataView(block);
    for (let frame = 0; frame < count; frame++) {
      let left = 0;
      let right = 0;
      for (const source of sources) {
        left += source.left[offset + frame] * source.gain;
        right += source.right[offset + frame] * source.gain;
      }
      pcm.setInt16(frame * 4, toPcm(left), true);
      pcm.setInt16(frame * 4 + 2, toPcm(right), true);
    }
    blocks.push(block);
    // Yield between blocks (including the first) to keep controls responsive
    // and give route changes a chance to abort an in-progress export.
    await new Promise<void>((resolve) => setTimeout(resolve, 0));
  }

  signal?.throwIfAborted();
  return new Blob(blocks, { type: "audio/wav" });
}
