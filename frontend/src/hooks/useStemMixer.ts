import { useCallback, useEffect, useRef, useState } from "react";

import { api, ApiError, type AudioStem } from "../services/api";
import { createStemMixWav } from "../lib/stemMixExport";

type LoadStatus = "empty" | "loading" | "ready" | "error";

interface UseStemMixerResult {
  status: LoadStatus;
  error: string;
  isUnauthorized: boolean;
  playbackError: string;
  isExporting: boolean;
  exportError: string;
  downloadMix: (filename: string) => Promise<void>;
  currentTime: number;
  duration: number;
  isPlaying: boolean;
  isLooping: boolean;
  volume: number;
  isMuted: boolean;
  playbackRate: number;
  stemVolumes: Record<string, number>;
  mutedStems: Record<string, boolean>;
  toggle: () => void;
  pause: () => void;
  stop: () => void;
  seek: (time: number) => void;
  skip: (delta: number) => void;
  toggleLoop: () => void;
  toggleMute: () => void;
  setVolume: (volume: number) => void;
  setPlaybackRate: (rate: number) => void;
  setStemVolume: (stemId: string, volume: number) => void;
  toggleStemMute: (stemId: string) => void;
  resetMix: () => void;
  retry: () => void;
}

const DEFAULT_PLAYBACK_RATE = 1;
const MIN_PLAYBACK_RATE = 0.25;
const MAX_PLAYBACK_RATE = 2;
const SOURCE_START_DELAY_SECONDS = 0.03;
const VOLUME_RAMP_SECONDS = 0.015;

function clamp(value: number, min: number, max: number): number {
  return Math.min(Math.max(value, min), max);
}

export function useStemMixer(audioId: string, stems: AudioStem[]): UseStemMixerResult {
  const sourceIdentity = `${audioId}:${stems.map((stem) => stem.id).join(",")}`;
  const [playbackError, setPlaybackError] = useState("");
  const [currentTime, setCurrentTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [isPlaying, setIsPlaying] = useState(false);
  const [isLooping, setIsLooping] = useState(false);
  const [volume, setVolumeState] = useState(1);
  const [isMuted, setIsMuted] = useState(false);
  const [playbackRate, setPlaybackRateState] = useState(DEFAULT_PLAYBACK_RATE);
  const [stemVolumes, setStemVolumes] = useState<Record<string, number>>({});
  const [mutedStems, setMutedStems] = useState<Record<string, boolean>>({});
  const [retryToken, setRetryToken] = useState(0);
  const [exportState, setExportState] = useState({ key: "", isExporting: false, error: "" });
  const loadKey = JSON.stringify([sourceIdentity, retryToken]);
  const [loadState, setLoadState] = useState<{
    key: string;
    status: LoadStatus;
    error: string;
    isUnauthorized: boolean;
  }>(() => ({
    key: loadKey,
    status: stems.length ? "loading" : "empty",
    error: "",
    isUnauthorized: false,
  }));
  const initialStemVolumes = Object.fromEntries(stems.map((stem) => [stem.id, 100]));
  const initialStemMutes = Object.fromEntries(stems.map((stem) => [stem.id, false]));

  const exportControllerRef = useRef<AbortController | null>(null);
  const contextRef = useRef<AudioContext | null>(null);
  const activeSourceIdentityRef = useRef(sourceIdentity);
  const buffersRef = useRef(new Map<string, AudioBuffer>());
  const gainsRef = useRef(new Map<string, GainNode>());
  const masterGainRef = useRef<GainNode | null>(null);
  const pitchCompensatorRef = useRef<AudioWorkletNode | null>(null);
  const sourcesRef = useRef(new Map<string, AudioBufferSourceNode>());
  const generationRef = useRef(0);
  const offsetRef = useRef(0);
  const startedAtRef = useRef(0);
  const playingRef = useRef(false);
  const durationRef = useRef(0);
  const loopingRef = useRef(false);
  const volumeRef = useRef(1);
  const mutedRef = useRef(false);
  const playbackRateRef = useRef(DEFAULT_PLAYBACK_RATE);
  const stemVolumesRef = useRef<Record<string, number>>({});
  const mutedStemsRef = useRef<Record<string, boolean>>({});

  const stopSources = useCallback(() => {
    generationRef.current += 1;
    for (const source of sourcesRef.current.values()) {
      source.onended = null;
      source.stop();
      source.disconnect();
    }
    sourcesRef.current.clear();
  }, []);

  const getCurrentPosition = useCallback(() => {
    const context = contextRef.current;
    if (!playingRef.current || !context) return offsetRef.current;

    const elapsed = Math.max(0, context.currentTime - startedAtRef.current);
    const position = offsetRef.current + elapsed * playbackRateRef.current;
    const limit = durationRef.current;
    if (loopingRef.current && limit > 0) return position % limit;
    return Math.min(position, limit);
  }, []);

  useEffect(() => {
    let cancelled = false;
    activeSourceIdentityRef.current = loadKey;
    const controller = new AbortController();
    const currentStems = [...stems];
    const bufferMap = buffersRef.current;
    const gainMap = gainsRef.current;
    const initialVolumes = Object.fromEntries(currentStems.map((stem) => [stem.id, 100]));
    const initialMutes = Object.fromEntries(currentStems.map((stem) => [stem.id, false]));

    stopSources();
    buffersRef.current.clear();
    gainsRef.current.clear();
    masterGainRef.current = null;
    offsetRef.current = 0;
    durationRef.current = 0;
    playingRef.current = false;
    stemVolumesRef.current = initialVolumes;
    mutedStemsRef.current = initialMutes;

    if (!audioId || currentStems.length === 0) {
      return () => {
        cancelled = true;
        if (activeSourceIdentityRef.current === loadKey) {
          activeSourceIdentityRef.current = "";
        }
      };
    }

    const AudioContextConstructor = window.AudioContext;
    if (typeof AudioContextConstructor === "undefined") {
      void Promise.resolve().then(() => {
        if (!cancelled) {
          setLoadState({
            key: loadKey,
            status: "error",
            error: "This browser does not support Web Audio stem mixing.",
            isUnauthorized: false,
          });
        }
      });
      return () => {
        cancelled = true;
        if (activeSourceIdentityRef.current === loadKey) {
          activeSourceIdentityRef.current = "";
        }
      };
    }

    let context: AudioContext;
    try {
      context = new AudioContextConstructor();
    } catch {
      void Promise.resolve().then(() => {
        if (!cancelled) {
          setLoadState({
            key: loadKey,
            status: "error",
            error: "Web Audio could not be initialized in this browser.",
            isUnauthorized: false,
          });
        }
      });
      return () => {
        cancelled = true;
        if (activeSourceIdentityRef.current === loadKey) {
          activeSourceIdentityRef.current = "";
        }
      };
    }
    contextRef.current = context;
    let contextClosed = false;
    const closeContext = () => {
      if (contextClosed) return;
      contextClosed = true;
      void context.close();
    };

    const pitchWorkletPromise =
      typeof AudioWorkletNode !== "undefined" && context.audioWorklet
        ? context.audioWorklet
            .addModule(`${import.meta.env.BASE_URL}pitch-compensator-worklet.js`)
            .then(() => true)
            .catch(() => false)
        : Promise.resolve(false);

    const stemsPromise = Promise.all(
      currentStems.map(async (stem) => {
        const access = await api.getAudioAccessUrl(stem.id, "inline");
        if (cancelled) return null;

        const response = await fetch(access.url, { signal: controller.signal });
        if (!response.ok) {
          throw new Error(`Could not download ${stem.original_filename}.`);
        }

        const encodedAudio = await response.arrayBuffer();
        const buffer = await context.decodeAudioData(encodedAudio);
        return { stem, buffer };
      }),
    );

    void Promise.all([stemsPromise, pitchWorkletPromise])
      .then(([loadedStems, hasPitchWorklet]) => {
        if (cancelled) return;

        const validStems = loadedStems.filter(
          (entry): entry is { stem: AudioStem; buffer: AudioBuffer } => entry !== null,
        );
        if (validStems.length !== currentStems.length) {
          throw new Error("Stem loading was interrupted.");
        }

        const mixerGain = context.createGain();
        mixerGain.gain.value = mutedRef.current ? 0 : volumeRef.current;

        if (hasPitchWorklet) {
          try {
            const pitchNode = new AudioWorkletNode(context, "pitch-compensator-processor", {
              numberOfInputs: 1,
              numberOfOutputs: 1,
              outputChannelCount: [2],
            });
            const pitchParam = pitchNode.parameters.get("pitchFactor");
            if (pitchParam) {
              pitchParam.setValueAtTime(1 / playbackRateRef.current, context.currentTime);
            }
            mixerGain.connect(pitchNode);
            pitchNode.connect(context.destination);
            pitchCompensatorRef.current = pitchNode;
          } catch {
            pitchCompensatorRef.current = null;
            mixerGain.connect(context.destination);
          }
        } else {
          pitchCompensatorRef.current = null;
          mixerGain.connect(context.destination);
        }

        masterGainRef.current = mixerGain;

        for (const { stem, buffer } of validStems) {
          const gain = context.createGain();
          gain.gain.value = initialVolumes[stem.id] / 100;
          gain.connect(mixerGain);
          buffersRef.current.set(stem.id, buffer);
          gainsRef.current.set(stem.id, gain);
        }

        const commonDuration = Math.min(...validStems.map(({ buffer }) => buffer.duration));
        durationRef.current = commonDuration;
        setCurrentTime(0);
        setDuration(commonDuration);
        setIsPlaying(false);
        setPlaybackError("");
        setStemVolumes(initialVolumes);
        setMutedStems(initialMutes);
        setExportState({ key: loadKey, isExporting: false, error: "" });
        setLoadState({
          key: loadKey,
          status: "ready",
          error: "",
          isUnauthorized: false,
        });
      })
      .catch((requestError: unknown) => {
        if (cancelled) return;
        stopSources();
        bufferMap.clear();
        gainMap.clear();
        pitchCompensatorRef.current?.disconnect();
        pitchCompensatorRef.current = null;
        masterGainRef.current = null;
        if (contextRef.current === context) contextRef.current = null;
        closeContext();
        setLoadState({
          key: loadKey,
          status: "error",
          isUnauthorized: requestError instanceof ApiError && requestError.status === 401,
          error: "Could not load the separated audio. Refresh the stems and try again.",
        });
      });

    return () => {
      cancelled = true;
      if (activeSourceIdentityRef.current === loadKey) {
        activeSourceIdentityRef.current = "";
      }
      controller.abort();
      exportControllerRef.current?.abort();
      exportControllerRef.current = null;
      stopSources();
      bufferMap.clear();
      gainMap.clear();
      pitchCompensatorRef.current?.disconnect();
      pitchCompensatorRef.current = null;
      masterGainRef.current = null;
      if (contextRef.current === context) contextRef.current = null;
      closeContext();
    };
  }, [audioId, loadKey, stems, stopSources]);

  const startPlayback = useCallback(async (offset: number) => {
    if (activeSourceIdentityRef.current !== loadKey) return;
    const context = contextRef.current;
    if (!context || buffersRef.current.size === 0 || durationRef.current <= 0) return;

    stopSources();
    try {
      if (context.state === "suspended") await context.resume();

      const startAt = context.currentTime + SOURCE_START_DELAY_SECONDS;
      const generation = generationRef.current;
      const startOffset = loopingRef.current
        ? clamp(offset, 0, durationRef.current) % durationRef.current
        : clamp(offset, 0, durationRef.current);

      for (const [stemId, buffer] of buffersRef.current) {
        const gain = gainsRef.current.get(stemId);
        if (!gain) throw new Error(`Missing gain node for stem ${stemId}.`);

        const source = context.createBufferSource();
        source.buffer = buffer;
        source.playbackRate.value = playbackRateRef.current;
        source.loop = loopingRef.current;
        source.loopStart = 0;
        source.loopEnd = durationRef.current;
        source.connect(gain);
        source.onended = () => {
          if (generation !== generationRef.current || loopingRef.current) return;
          stopSources();
          offsetRef.current = durationRef.current;
          playingRef.current = false;
          setCurrentTime(durationRef.current);
          setIsPlaying(false);
        };
        source.start(startAt, startOffset);
        sourcesRef.current.set(stemId, source);
      }

      if (sourcesRef.current.size === 0) throw new Error("No stem audio sources could be started.");
      offsetRef.current = startOffset;
      startedAtRef.current = startAt;
      playingRef.current = true;
      setCurrentTime(startOffset);
      setIsPlaying(true);
      setPlaybackError("");
    } catch (error: unknown) {
      stopSources();
      playingRef.current = false;
      setIsPlaying(false);
      throw error;
    }
  }, [loadKey, stopSources]);

  const pause = useCallback(() => {
    if (!playingRef.current) return;
    offsetRef.current = getCurrentPosition();
    stopSources();
    playingRef.current = false;
    setCurrentTime(offsetRef.current);
    setIsPlaying(false);
  }, [getCurrentPosition, stopSources]);

  const toggle = useCallback(() => {
    if (playingRef.current) {
      pause();
      return;
    }
    void startPlayback(offsetRef.current).catch(() => {
      setPlaybackError("Playback could not be started. Please try again.");
    });
  }, [pause, startPlayback]);

  const stop = useCallback(() => {
    stopSources();
    offsetRef.current = 0;
    playingRef.current = false;
    setCurrentTime(0);
    setIsPlaying(false);
  }, [stopSources]);

  const seek = useCallback((time: number) => {
    const nextTime = clamp(time, 0, durationRef.current);
    const wasPlaying = playingRef.current;
    offsetRef.current = nextTime;
    setCurrentTime(nextTime);

    if (wasPlaying && nextTime < durationRef.current) {
      void startPlayback(nextTime).catch(() => {
        setPlaybackError("Playback could not be resumed after seeking.");
      });
    } else if (wasPlaying) {
      stopSources();
      playingRef.current = false;
      setIsPlaying(false);
    }
  }, [startPlayback, stopSources]);

  const skip = useCallback((delta: number) => {
    seek(getCurrentPosition() + delta);
  }, [getCurrentPosition, seek]);

  const toggleLoop = useCallback(() => {
    const nextLooping = !loopingRef.current;
    loopingRef.current = nextLooping;
    setIsLooping(nextLooping);
    for (const source of sourcesRef.current.values()) {
      source.loop = nextLooping;
      source.loopStart = 0;
      source.loopEnd = durationRef.current;
    }
  }, []);

  const setVolume = useCallback((nextVolume: number) => {
    const next = clamp(nextVolume, 0, 1);
    volumeRef.current = next;
    const context = contextRef.current;
    const masterGain = masterGainRef.current;
    if (context && masterGain) {
      masterGain.gain.setTargetAtTime(
        next,
        context.currentTime,
        VOLUME_RAMP_SECONDS,
      );
    }
    setVolumeState(next);
    setIsMuted(next === 0);
    mutedRef.current = next === 0;
  }, []);

  const toggleMute = useCallback(() => {
    const nextMuted = !mutedRef.current;
    mutedRef.current = nextMuted;
    const context = contextRef.current;
    const masterGain = masterGainRef.current;
    if (context && masterGain) {
      masterGain.gain.setTargetAtTime(
        nextMuted ? 0 : volumeRef.current,
        context.currentTime,
        VOLUME_RAMP_SECONDS,
      );
    }
    setIsMuted(nextMuted);
  }, []);

  const setPlaybackRate = useCallback((rate: number) => {
    const nextRate = clamp(rate, MIN_PLAYBACK_RATE, MAX_PLAYBACK_RATE);
    const context = contextRef.current;
    if (context) {
      const pitchParam = pitchCompensatorRef.current?.parameters.get("pitchFactor");
      if (pitchParam) {
        pitchParam.setValueAtTime(1 / nextRate, context.currentTime);
      }
      if (playingRef.current) {
        offsetRef.current = getCurrentPosition();
        startedAtRef.current = context.currentTime;
        for (const source of sourcesRef.current.values()) {
          source.playbackRate.setValueAtTime(nextRate, context.currentTime);
        }
      }
    }
    playbackRateRef.current = nextRate;
    setPlaybackRateState(nextRate);
  }, [getCurrentPosition]);

  const setStemVolume = useCallback((stemId: string, stemVolume: number) => {
    const nextVolume = clamp(stemVolume, 0, 100);
    const nextVolumes = { ...stemVolumesRef.current, [stemId]: nextVolume };
    stemVolumesRef.current = nextVolumes;
    setStemVolumes(nextVolumes);

    const context = contextRef.current;
    const gain = gainsRef.current.get(stemId);
    if (context && gain) {
      gain.gain.setTargetAtTime(
        mutedStemsRef.current[stemId] ? 0 : nextVolume / 100,
        context.currentTime,
        VOLUME_RAMP_SECONDS,
      );
    }
  }, []);

  const toggleStemMute = useCallback((stemId: string) => {
    const nextMuted = {
      ...mutedStemsRef.current,
      [stemId]: !mutedStemsRef.current[stemId],
    };
    mutedStemsRef.current = nextMuted;
    setMutedStems(nextMuted);

    const context = contextRef.current;
    const gain = gainsRef.current.get(stemId);
    if (context && gain) {
      gain.gain.setTargetAtTime(
        nextMuted[stemId] ? 0 : (stemVolumesRef.current[stemId] ?? 100) / 100,
        context.currentTime,
        VOLUME_RAMP_SECONDS,
      );
    }
  }, []);

  const resetMix = useCallback(() => {
    const defaultVolumes = Object.fromEntries(
      Array.from(buffersRef.current.keys(), (stemId) => [stemId, 100]),
    );
    const defaultMutes = Object.fromEntries(
      Array.from(buffersRef.current.keys(), (stemId) => [stemId, false]),
    );
    stemVolumesRef.current = defaultVolumes;
    mutedStemsRef.current = defaultMutes;
    setStemVolumes(defaultVolumes);
    setMutedStems(defaultMutes);

    const context = contextRef.current;
    if (!context) return;
    for (const gain of gainsRef.current.values()) {
      gain.gain.setTargetAtTime(1, context.currentTime, VOLUME_RAMP_SECONDS);
    }
  }, []);

  const retry = useCallback(() => {
    setRetryToken((current) => current + 1);
  }, []);

  useEffect(() => {
    if (!isPlaying) return;
    const timer = window.setInterval(() => {
      setCurrentTime(getCurrentPosition());
    }, 100);
    return () => window.clearInterval(timer);
  }, [getCurrentPosition, isPlaying]);

  const isCurrentLoad = loadState.key === loadKey;
  const currentStatus = isCurrentLoad
    ? loadState.status
    : audioId && stems.length > 0
      ? "loading"
      : "empty";

  const downloadMix = useCallback(async (filename: string) => {
    if (currentStatus !== "ready" || activeSourceIdentityRef.current !== loadKey ||
        exportControllerRef.current || buffersRef.current.size === 0) return;

    const controller = new AbortController();
    exportControllerRef.current = controller;
    setExportState({ key: loadKey, isExporting: true, error: "" });
    const inputs = Array.from(buffersRef.current, ([id, buffer]) => ({
      buffer,
      gain: mutedStemsRef.current[id] ? 0 : (stemVolumesRef.current[id] ?? 100) / 100,
    }));

    try {
      const blob = await createStemMixWav(inputs, controller.signal);
      if (controller.signal.aborted || activeSourceIdentityRef.current !== loadKey) return;
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      try {
        const baseName = filename.replace(/\.[^.]+$/, "") || "audio";
        link.href = url;
        link.download = `${baseName}-stem-mix.wav`;
        document.body.appendChild(link);
        link.click();
      } finally {
        link.remove();
        // Keep the URL alive long enough for the browser to start downloading.
        const revoke = URL.revokeObjectURL.bind(URL);
        window.setTimeout(() => revoke(url), 30_000);
      }
    } catch (error: unknown) {
      if (!controller.signal.aborted && activeSourceIdentityRef.current === loadKey) {
        setExportState({ key: loadKey, isExporting: false, error: error instanceof Error
          ? error.message : "Could not export the stem mix. Please try again." });
      }
    } finally {
      if (exportControllerRef.current === controller) {
        exportControllerRef.current = null;
        if (!controller.signal.aborted && activeSourceIdentityRef.current === loadKey) {
          setExportState((state) => ({ ...state, isExporting: false }));
        }
      }
    }
  }, [currentStatus, loadKey]);

  return {
    status: currentStatus,
    error: isCurrentLoad ? loadState.error : "",
    isUnauthorized: isCurrentLoad && loadState.isUnauthorized,
    playbackError: isCurrentLoad && currentStatus === "ready" ? playbackError : "",
    isExporting: exportState.key === loadKey && exportState.isExporting,
    exportError: exportState.key === loadKey ? exportState.error : "",
    downloadMix,
    currentTime: isCurrentLoad ? currentTime : 0,
    duration: isCurrentLoad ? duration : 0,
    isPlaying: isCurrentLoad && isPlaying,
    isLooping,
    volume,
    isMuted,
    playbackRate,
    stemVolumes: isCurrentLoad ? stemVolumes : initialStemVolumes,
    mutedStems: isCurrentLoad ? mutedStems : initialStemMutes,
    toggle,
    pause,
    stop,
    seek,
    skip,
    toggleLoop,
    toggleMute,
    setVolume,
    setPlaybackRate,
    setStemVolume,
    toggleStemMute,
    resetMix,
    retry,
  };
}
