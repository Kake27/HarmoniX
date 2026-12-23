import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useStemMixer } from "./useStemMixer";
import { createStemMixWav } from "../lib/stemMixExport";

vi.mock("../lib/stemMixExport", () => ({ createStemMixWav: vi.fn() }));
import { api, ApiError, type AudioStem } from "../services/api";

vi.mock("../services/api", () => ({
  api: {
    getAudioAccessUrl: vi.fn(),
  },
  ApiError: class ApiError extends Error {
    status: number;

    constructor(message: string, status: number) {
      super(message);
      this.status = status;
    }
  },
}));

class FakeAudioParam {
  value = 1;
  setTargetAtTime = vi.fn((value: number) => {
    this.value = value;
  });
  setValueAtTime = vi.fn((value: number) => {
    this.value = value;
  });
}

class FakeGainNode {
  gain = new FakeAudioParam();
  connect = vi.fn();
  disconnect = vi.fn();
}

class FakeBufferSource {
  buffer: AudioBuffer | null = null;
  playbackRate = new FakeAudioParam();
  loop = false;
  loopStart = 0;
  loopEnd = 0;
  onended: (() => void) | null = null;
  connect = vi.fn();
  disconnect = vi.fn();
  start = vi.fn((_when: number, _offset?: number) => undefined);
  stop = vi.fn();
}

class FakeAudioContext {
  static instances: FakeAudioContext[] = [];
  currentTime = 0;
  state: AudioContextState = "running";
  destination = {};
  gains: FakeGainNode[] = [];
  sources: FakeBufferSource[] = [];
  decodeAudioData = vi.fn(async () => ({ duration: 12 }) as AudioBuffer);
  resume = vi.fn(async () => {
    this.state = "running";
  });
  close = vi.fn(async () => {
    this.state = "closed";
  });

  constructor() {
    FakeAudioContext.instances.push(this);
  }

  createGain() {
    const node = new FakeGainNode();
    this.gains.push(node);
    return node as unknown as GainNode;
  }

  createBufferSource() {
    const source = new FakeBufferSource();
    this.sources.push(source);
    return source as unknown as AudioBufferSourceNode;
  }
}

const stems: AudioStem[] = [
  {
    id: "vocals-id",
    name: "vocals",
    original_filename: "vocals.flac",
    file_format: "flac",
    file_size_bytes: 512,
    duration: 12,
    sample_rate: 44100,
    channels: 2,
  },
  {
    id: "drums-id",
    name: "drums",
    original_filename: "drums.flac",
    file_format: "flac",
    file_size_bytes: 512,
    duration: 12,
    sample_rate: 44100,
    channels: 2,
  },
];

const mockedApi = vi.mocked(api);
const originalAudioContext = window.AudioContext;

beforeEach(() => {
  vi.clearAllMocks();
  FakeAudioContext.instances = [];
  Object.defineProperty(window, "AudioContext", {
    configurable: true,
    value: FakeAudioContext,
  });
  mockedApi.getAudioAccessUrl.mockImplementation(async (audioId) => ({
    url: `https://storage.example/${audioId}`,
    expires_in: 900,
  }));
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => ({
      ok: true,
      arrayBuffer: async () => new ArrayBuffer(8),
    })),
  );
});

afterEach(() => {
  Object.defineProperty(window, "AudioContext", {
    configurable: true,
    value: originalAudioContext,
  });
  vi.unstubAllGlobals();
});

describe("useStemMixer", () => {
  it("loads each signed stem and starts all sources at the same time and offset", async () => {
    const { result } = renderHook(() => useStemMixer("track-id", stems));
    await waitFor(() => expect(result.current.status).toBe("ready"));

    expect(mockedApi.getAudioAccessUrl).toHaveBeenCalledTimes(2);
    expect(result.current.duration).toBe(12);
    expect(result.current.stemVolumes).toEqual({ "vocals-id": 100, "drums-id": 100 });

    act(() => result.current.seek(3));
    act(() => result.current.toggle());
    await waitFor(() => expect(result.current.isPlaying).toBe(true));

    const sources = FakeAudioContext.instances[0].sources;
    expect(sources).toHaveLength(2);
    expect(sources[0].start).toHaveBeenCalledWith(
      expect.any(Number),
      3,
    );
    expect(sources[1].start).toHaveBeenCalledWith(
      sources[0].start.mock.calls[0][0],
      3,
    );
  });

  it("changes each stem gain independently and restores the full mix on reset", async () => {
    const { result } = renderHook(() => useStemMixer("track-id", stems));
    await waitFor(() => expect(result.current.status).toBe("ready"));
    const context = FakeAudioContext.instances[0];
    const vocalsGain = context.gains[1];
    const drumsGain = context.gains[2];

    act(() => result.current.setStemVolume("vocals-id", 35));
    expect(vocalsGain.gain.value).toBe(0.35);
    expect(drumsGain.gain.value).toBe(1);

    act(() => result.current.toggleStemMute("vocals-id"));
    expect(vocalsGain.gain.value).toBe(0);

    act(() => result.current.resetMix());
    expect(result.current.stemVolumes).toEqual({ "vocals-id": 100, "drums-id": 100 });
    expect(result.current.mutedStems).toEqual({ "vocals-id": false, "drums-id": false });
    expect(vocalsGain.gain.value).toBe(1);
    expect(drumsGain.gain.value).toBe(1);
  });

  it("exports current per-stem gains without refetching or changing playback", async () => {
    const { result } = renderHook(() => useStemMixer("track-id", stems));
    await waitFor(() => expect(result.current.status).toBe("ready"));
    const createUrl = vi.fn(() => "blob:mix");
    const revokeUrl = vi.fn();
    vi.stubGlobal("URL", Object.assign(class extends URL {}, {
      createObjectURL: createUrl, revokeObjectURL: revokeUrl,
    }));
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      expect(this.download).toBe("track-stem-mix.wav");
      expect(this.href).toBe("blob:mix");
    });
    vi.mocked(createStemMixWav).mockResolvedValueOnce(new Blob(["mix"], { type: "audio/wav" }));
    try {
      act(() => {
        result.current.setStemVolume("vocals-id", 35);
        result.current.toggleStemMute("drums-id");
        result.current.setVolume(0.2);
        result.current.setPlaybackRate(1.5);
      });
      await act(async () => result.current.downloadMix("track.mp3"));
      expect(vi.mocked(createStemMixWav)).toHaveBeenCalledWith([
        { buffer: expect.any(Object), gain: 0.35 },
        { buffer: expect.any(Object), gain: 0 },
      ], expect.any(AbortSignal));
      expect(click).toHaveBeenCalledOnce();
      expect(mockedApi.getAudioAccessUrl).toHaveBeenCalledTimes(2);
      expect(result.current.playbackRate).toBe(1.5);
      expect(result.current.volume).toBe(0.2);
      expect(result.current.isExporting).toBe(false);
      expect(result.current.exportError).toBe("");
    } finally {
      click.mockRestore();
    }
  });

  it("cancels a running mix export when the source changes", async () => {
    const { result, rerender } = renderHook(({ id }) => useStemMixer(id, stems), {
      initialProps: { id: "track-id" },
    });
    await waitFor(() => expect(result.current.status).toBe("ready"));
    let finish!: (blob: Blob) => void;
    vi.mocked(createStemMixWav).mockImplementationOnce(() =>
      new Promise((resolve) => { finish = resolve; }),
    );
    let exporting!: Promise<void>;
    act(() => { exporting = result.current.downloadMix("old-track.mp3"); });
    expect(result.current.isExporting).toBe(true);
    const signal = vi.mocked(createStemMixWav).mock.calls[0][1];
    rerender({ id: "new-track-id" });
    expect(signal?.aborted).toBe(true);
    await act(async () => {
      finish(new Blob(["old mix"]));
      await exporting;
    });
    await waitFor(() => expect(result.current.status).toBe("ready"));
    expect(result.current.isExporting).toBe(false);
    expect(result.current.exportError).toBe("");
  });

  it("reports export failures independently of stem loading", async () => {
    const { result } = renderHook(() => useStemMixer("track-id", stems));
    await waitFor(() => expect(result.current.status).toBe("ready"));
    vi.mocked(createStemMixWav).mockRejectedValueOnce(new Error("Export failed"));
    await act(async () => result.current.downloadMix("track.mp3"));
    expect(result.current.status).toBe("ready");
    expect(result.current.exportError).toBe("Export failed");
    expect(result.current.isExporting).toBe(false);
  });

  it("applies master volume changes and mute state to the output gain", async () => {
    const { result } = renderHook(() => useStemMixer("track-id", stems));
    await waitFor(() => expect(result.current.status).toBe("ready"));
    const masterGain = FakeAudioContext.instances[0].gains[0];

    act(() => result.current.setVolume(0.4));
    expect(masterGain.gain.value).toBe(0.4);
    act(() => result.current.toggleMute());
    expect(masterGain.gain.value).toBe(0);
    act(() => result.current.toggleMute());
    expect(masterGain.gain.value).toBe(0.4);
  });

  it("preserves position and applies one playback rate to every synchronized stem", async () => {
    const { result } = renderHook(() => useStemMixer("track-id", stems));
    await waitFor(() => expect(result.current.status).toBe("ready"));

    act(() => result.current.toggle());
    await waitFor(() => expect(result.current.isPlaying).toBe(true));
    const context = FakeAudioContext.instances[0];
    context.currentTime = 4;

    act(() => result.current.pause());
    expect(result.current.currentTime).toBeCloseTo(3.97);
    expect(result.current.isPlaying).toBe(false);

    act(() => result.current.seek(5));
    expect(result.current.currentTime).toBe(5);
    act(() => result.current.setPlaybackRate(1.5));
    expect(result.current.playbackRate).toBe(1.5);

    act(() => result.current.toggle());
    await waitFor(() => expect(result.current.isPlaying).toBe(true));
    const resumedSources = context.sources.slice(-2);
    expect(resumedSources[0].start).toHaveBeenCalledWith(expect.any(Number), 5);
    expect(resumedSources[1].start).toHaveBeenCalledWith(
      resumedSources[0].start.mock.calls[0][0],
      5,
    );

    context.currentTime = 6;
    act(() => result.current.setPlaybackRate(1.25));
    expect(resumedSources.map((source) => source.playbackRate.value)).toEqual([1.25, 1.25]);
    expect(resumedSources[0].playbackRate.setValueAtTime).toHaveBeenCalledWith(1.25, 6);
    expect(resumedSources[1].playbackRate.setValueAtTime).toHaveBeenCalledWith(1.25, 6);
  });

  it("reports failed stem loads and offers another loading attempt", async () => {
    mockedApi.getAudioAccessUrl.mockRejectedValueOnce(new Error("network error"));
    const { result } = renderHook(() => useStemMixer("track-id", stems));

    await waitFor(() => expect(result.current.status).toBe("error"));
    expect(result.current.error).toContain("Could not load the separated audio");

    mockedApi.getAudioAccessUrl.mockResolvedValue({
      url: "https://storage.example/retry",
      expires_in: 900,
    });
    act(() => result.current.retry());
    await waitFor(() => expect(result.current.status).toBe("ready"));
  });

  it("reports unauthorized signed-URL requests to the page", async () => {
    mockedApi.getAudioAccessUrl.mockRejectedValueOnce(new ApiError("expired", 401));
    const { result } = renderHook(() => useStemMixer("track-id", stems));

    await waitFor(() => expect(result.current.isUnauthorized).toBe(true));
    expect(result.current.status).toBe("error");
  });

  it("explains when Web Audio is unavailable", async () => {
    Object.defineProperty(window, "AudioContext", { configurable: true, value: undefined });
    const { result } = renderHook(() => useStemMixer("track-id", stems));

    await waitFor(() => expect(result.current.status).toBe("error"));
    expect(result.current.error).toContain("does not support Web Audio");
  });

  it("wires post-mix pitch compensation worklet and updates pitchFactor inversely with tempo", async () => {
    const originalWorkletNode = window.AudioWorkletNode;
    const workletNodes: Array<{
      parameters: Map<string, FakeAudioParam>;
      connect: ReturnType<typeof vi.fn>;
      disconnect: ReturnType<typeof vi.fn>;
    }> = [];

    class FakeWorkletAudioContext extends FakeAudioContext {
      audioWorklet = {
        addModule: vi.fn(async () => undefined),
      };
    }

    class FakeAudioWorkletNode {
      parameters = new Map<string, FakeAudioParam>([["pitchFactor", new FakeAudioParam()]]);
      connect = vi.fn();
      disconnect = vi.fn();

      constructor() {
        workletNodes.push(this);
      }
    }

    Object.defineProperty(window, "AudioContext", {
      configurable: true,
      value: FakeWorkletAudioContext,
    });
    Object.defineProperty(window, "AudioWorkletNode", {
      configurable: true,
      value: FakeAudioWorkletNode,
    });

    try {
      const { result } = renderHook(() => useStemMixer("track-id", stems));
      await waitFor(() => expect(result.current.status).toBe("ready"));

      expect(workletNodes).toHaveLength(1);
      const pitchParam = workletNodes[0].parameters.get("pitchFactor")!;
      expect(pitchParam.setValueAtTime).toHaveBeenCalledWith(1, 0);

      act(() => result.current.setPlaybackRate(1.25));
      expect(pitchParam.setValueAtTime).toHaveBeenLastCalledWith(0.8, 0);

      act(() => result.current.setPlaybackRate(0.5));
      expect(pitchParam.setValueAtTime).toHaveBeenLastCalledWith(2, 0);
    } finally {
      Object.defineProperty(window, "AudioWorkletNode", {
        configurable: true,
        value: originalWorkletNode,
      });
    }
  });
});
