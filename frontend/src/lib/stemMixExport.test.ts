import { describe, expect, it } from "vitest";
import { createStemMixWav } from "./stemMixExport";

function audioBuffer(channels: number[][], sampleRate = 44100): AudioBuffer {
  const data = channels.map((channel) => new Float32Array(channel));
  return {
    sampleRate,
    length: data[0].length,
    numberOfChannels: data.length,
    getChannelData: (channel: number) => data[channel],
  } as AudioBuffer;
}

function readBlob(blob: Blob): Promise<DataView> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(new DataView(reader.result as ArrayBuffer));
    reader.onerror = () => reject(reader.error);
    reader.readAsArrayBuffer(blob);
  });
}

describe("createStemMixWav", () => {
  it("writes a valid stereo PCM WAV with weighted, muted and mono stems", async () => {
    const blob = await createStemMixWav([
      { buffer: audioBuffer([[0.5, -0.5, 1], [0.25, -0.25, 1]]), gain: 0.5 },
      { buffer: audioBuffer([[0.25, 0.25]]), gain: 1 },
      { buffer: audioBuffer([[1, 1], [1, 1]]), gain: 0 },
    ]);
    const wav = await readBlob(blob);

    expect(blob.type).toBe("audio/wav");
    expect(wav.byteLength).toBe(52); // shortest stem: two stereo frames
    expect(wav.getUint32(0, false)).toBe(0x52494646); // RIFF
    expect(wav.getUint32(4, true)).toBe(44);
    expect(wav.getUint32(8, false)).toBe(0x57415645); // WAVE
    expect(wav.getUint16(20, true)).toBe(1);
    expect(wav.getUint16(22, true)).toBe(2);
    expect(wav.getUint32(24, true)).toBe(44100);
    expect(wav.getUint16(34, true)).toBe(16);
    expect(wav.getUint32(40, true)).toBe(8);
    expect([44, 46, 48, 50].map((offset) => wav.getInt16(offset, true))).toEqual([
      16384, 12288, 0, 4096,
    ]);
  });

  it("clips out-of-range samples without wrapping and exports muted stems as silence", async () => {
    const buffer = audioBuffer([[1, -1], [1, -1]]);
    const loud = await readBlob(await createStemMixWav([{ buffer, gain: 1 }, { buffer, gain: 1 }]));
    expect([44, 46, 48, 50].map((offset) => loud.getInt16(offset, true))).toEqual([
      32767, 32767, -32768, -32768,
    ]);
    const silent = await readBlob(await createStemMixWav([{ buffer, gain: 0 }]));
    expect([44, 46, 48, 50].map((offset) => silent.getInt16(offset, true))).toEqual([0, 0, 0, 0]);
  });

  it("rejects invalid formats and cancelled exports", async () => {
    await expect(createStemMixWav([])).rejects.toThrow("No separated audio");
    await expect(createStemMixWav([
      { buffer: audioBuffer([[1]]), gain: 1 },
      { buffer: audioBuffer([[1]], 48000), gain: 1 },
    ])).rejects.toThrow("format");
    const controller = new AbortController();
    const promise = createStemMixWav([{ buffer: audioBuffer([[0.5]]), gain: 1 }], controller.signal);
    controller.abort();
    await expect(promise).rejects.toMatchObject({ name: "AbortError" });
  });
});
