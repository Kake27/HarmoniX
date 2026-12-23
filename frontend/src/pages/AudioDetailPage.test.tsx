import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import AudioDetailPage from "./AudioDetailPage";
import { api, ApiError, type AnalyserResult, type PersistedAnalysis } from "../services/api";
import { useAuth } from "../contexts/AuthContext";
import { useStemMixer } from "../hooks/useStemMixer";

vi.mock("../contexts/AuthContext", () => ({
  useAuth: vi.fn(),
}));

vi.mock("../services/api", () => ({
  api: {
    getAudio: vi.fn(),
    getAudioAccessUrl: vi.fn(),
    analyseStoredAudio: vi.fn(),
    deleteAudio: vi.fn(),
    transposeAudio: vi.fn(),
  },
  ApiError: class ApiError extends Error {
    status: number;

    constructor(message: string, status: number) {
      super(message);
      this.name = "ApiError";
      this.status = status;
    }
  },
}));

vi.mock("../hooks/useStemMixer", () => ({
  useStemMixer: vi.fn(),
}));

const mockedUseAuth = vi.mocked(useAuth);
const mockedApi = vi.mocked(api);
const mockedUseStemMixer = vi.mocked(useStemMixer);

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

function audioResponse(
  overrides: Partial<Awaited<ReturnType<typeof api.getAudio>>> = {},
) {
  return {
    id: "track-123",
    user_id: "user-123",
    parent_audio_id: null,
    original_filename: "track.wav",
    file_format: "wav",
    file_size_bytes: 1024,
    duration: 180,
    sample_rate: 44100,
    channels: 2,
    status: "UPLOADED",
    created_at: "2025-01-01T00:00:00Z",
    analysis_status: "COMPLETED" as const,
    bpm: 120,
    musical_key: "C",
    mode: "major",
    analysis: {
      status: "COMPLETED" as const,
      analysis_version: "v1",
      created_at: "2025-01-01T00:00:00Z",
      bpm: 120,
      musical_key: "C",
      mode: "major",
      error_message: null,
      results: null,
    },
    stems: [
      {
        id: "vocals-id",
        name: "vocals",
        original_filename: "vocals.flac",
        file_format: "flac",
        file_size_bytes: 512,
        duration: 180,
        sample_rate: 44100,
        channels: 2,
      },
    ],
    ...overrides,
  };
}

function stemMixerState(overrides: Partial<ReturnType<typeof useStemMixer>> = {}) {
  return {
    status: "ready" as const,
    error: "",
    isUnauthorized: false,
    playbackError: "",
    isExporting: false,
    exportError: "",
    downloadMix: vi.fn(),
    currentTime: 0,
    duration: 180,
    isPlaying: false,
    isLooping: false,
    volume: 1,
    isMuted: false,
    playbackRate: 1,
    stemVolumes: { "vocals-id": 100 },
    mutedStems: { "vocals-id": false },
    toggle: vi.fn(),
    pause: vi.fn(),
    stop: vi.fn(),
    seek: vi.fn(),
    skip: vi.fn(),
    toggleLoop: vi.fn(),
    toggleMute: vi.fn(),
    setVolume: vi.fn(),
    setPlaybackRate: vi.fn(),
    setStemVolume: vi.fn(),
    toggleStemMute: vi.fn(),
    resetMix: vi.fn(),
    retry: vi.fn(),
    ...overrides,
  } satisfies ReturnType<typeof useStemMixer>;
}

function analysisWithResults(results: Record<string, AnalyserResult>): PersistedAnalysis {
  return {
    status: "COMPLETED",
    analysis_version: "v1",
    created_at: "2025-01-01T00:00:00Z",
    bpm: 120,
    musical_key: "C",
    mode: "major",
    error_message: null,
    results,
  };
}

function renderAudioDetail() {
  return render(audioDetailTree());
}

function audioDetailTree() {
  return (
    <MemoryRouter initialEntries={["/audio/track-123"]}>
      <Routes>
        <Route path="/audio/:audioId" element={<AudioDetailPage />} />
        <Route path="/" element={<p>Library destination</p>} />
        <Route path="/login" element={<p>Login destination</p>} />
      </Routes>
    </MemoryRouter>
  );
}

describe("AudioDetailPage playback rate", () => {
  beforeEach(() => {
    vi.clearAllMocks();

    mockedUseAuth.mockReturnValue({
      session: null,
      user: { id: "user-123", email: "listener@example.com" } as never,
      loading: false,
      signOut: vi.fn().mockResolvedValue(undefined),
    });

    mockedApi.getAudio.mockResolvedValue(audioResponse());
    mockedUseStemMixer.mockReturnValue(stemMixerState());

    mockedApi.getAudioAccessUrl.mockResolvedValue({
      url: "https://example.com/audio.wav",
      expires_in: 900,
    });

    mockedApi.transposeAudio.mockResolvedValue(new Blob(["audio"], { type: "audio/wav" }));
  });

  it("downloads the current stem mix from its own section", async () => {
    const downloadMix = vi.fn().mockResolvedValue(undefined);
    mockedUseStemMixer.mockReturnValue(stemMixerState({ downloadMix }));
    renderAudioDetail();
    const mixer = await screen.findByRole("region", { name: "Stem mixer" });
    fireEvent.click(within(mixer).getByRole("button", { name: "Download mix (WAV)" }));
    expect(downloadMix).toHaveBeenCalledWith("track.wav");
    expect(screen.getByRole("button", { name: "Download original" })).toBeInTheDocument();
    expect(mockedApi.getAudioAccessUrl).not.toHaveBeenCalled();
  });

  it("restores the original-track inline player with stem playback controls", async () => {
    renderAudioDetail();

    await waitFor(() => expect(mockedApi.getAudio).toHaveBeenCalledWith("track-123"));

    const slider = screen.getByRole("slider", { name: /playback speed in multiples of normal speed/i }) as HTMLInputElement;

    expect(slider.value).toBe("1");
    expect(document.querySelector('span[aria-live="polite"]')?.textContent).toBe("1×");
    expect(screen.getByRole("heading", { name: "Original track" })).toBeInTheDocument();
    expect(screen.getByText(/player controls play the separated stems together/i)).toBeInTheDocument();
    expect(screen.queryByLabelText("Play track.wav")).not.toBeInTheDocument();
    expect(mockedApi.getAudioAccessUrl).not.toHaveBeenCalledWith("track-123", "inline");
  });

  it("uses the inline player's transport to control stem playback", async () => {
    const mixer = stemMixerState();
    mockedUseStemMixer.mockReturnValue(mixer);
    renderAudioDetail();
    await screen.findByText("track.wav");

    fireEvent.click(screen.getByRole("button", { name: "Play track.wav player" }));

    expect(mixer.toggle).toHaveBeenCalledOnce();
  });

  it("updates the current playback rate when a quick-select option is chosen", async () => {
    renderAudioDetail();

    await waitFor(() => expect(mockedApi.getAudio).toHaveBeenCalledWith("track-123"));

    const slider = screen.getByRole("slider", { name: /playback speed in multiples of normal speed/i }) as HTMLInputElement;

    fireEvent.click(screen.getByRole("button", { name: /set playback speed to 1.5×/i }));

    expect(slider.value).toBe("1");
    expect(mockedUseStemMixer.mock.results[0].value.setPlaybackRate).toHaveBeenCalledWith(1.5);
  });

  it("forwards slider-selected playback rates and respects min/max limits", async () => {
    renderAudioDetail();

    await waitFor(() => expect(mockedApi.getAudio).toHaveBeenCalledWith("track-123"));

    const slider = screen.getByRole("slider", { name: /playback speed in multiples of normal speed/i }) as HTMLInputElement;

    fireEvent.change(slider, { target: { value: "0.25" } });
    fireEvent.change(slider, { target: { value: "2" } });
    expect(mockedUseStemMixer.mock.results[0].value.setPlaybackRate).toHaveBeenNthCalledWith(1, 0.25);
    expect(mockedUseStemMixer.mock.results[0].value.setPlaybackRate).toHaveBeenNthCalledWith(2, 2);
    expect(slider.max).toBe("2");
    expect(slider.min).toBe("0.25");
  });

  it("resets playback speed to default", async () => {
    const mixer = stemMixerState({ playbackRate: 1.5 });
    mockedUseStemMixer.mockReturnValue(mixer);
    renderAudioDetail();

    await waitFor(() => expect(mockedApi.getAudio).toHaveBeenCalledWith("track-123"));

    fireEvent.click(screen.getByRole("button", { name: /reset playback speed to default/i }));
    expect(mixer.setPlaybackRate).toHaveBeenCalledWith(1);
  });

  it("transposes the original audio and keeps stem playback speed off the preview", async () => {
    mockedUseStemMixer.mockReturnValue(stemMixerState({ playbackRate: 1.5 }));
    renderAudioDetail();

    await waitFor(() => expect(mockedApi.getAudio).toHaveBeenCalledWith("track-123"));

    fireEvent.change(screen.getByLabelText(/pitch shift in semitones/i), { target: { value: "2" } });
    fireEvent.click(screen.getByRole("button", { name: /transpose/i }));

    await waitFor(() => expect(mockedApi.transposeAudio).toHaveBeenCalledWith("track-123", 2));

    const transposedAudio = await screen.findByLabelText("Play transposed preview");
    expect(transposedAudio).toHaveAttribute("src", "blob:mock-audio-preview");
    expect((transposedAudio as HTMLMediaElement).playbackRate).toBe(1);
  });

  it("pauses the stem mix when the original-based transposed preview starts", async () => {
    const mixer = stemMixerState({ isPlaying: true });
    mockedUseStemMixer.mockReturnValue(mixer);
    const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    renderAudioDetail();
    await screen.findByText("track.wav");

    fireEvent.change(screen.getByLabelText(/pitch shift in semitones/i), {
      target: { value: "2" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Transpose" }));
    await screen.findByLabelText("Play transposed preview");
    fireEvent.click(screen.getByRole("button", { name: /^Play$/ }));

    expect(mixer.pause).toHaveBeenCalledOnce();
    expect(play).toHaveBeenCalledOnce();
  });

  it("disables transposition at zero semitones and shows the expected key when shifted", async () => {
    renderAudioDetail();
    await screen.findByText("track.wav");

    expect(screen.getByRole("button", { name: "Transpose" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Shift up one semitone" }));

    expect(screen.getByLabelText(/pitch shift in semitones/i)).toHaveAttribute(
      "aria-valuetext",
      "+1 semitone",
    );
    expect(screen.getByText("C♯ major")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Transpose" })).toBeEnabled();
    expect(mockedApi.transposeAudio).not.toHaveBeenCalled();
  });

  it("shows a transpose error and allows retrying the same selected shift", async () => {
    mockedApi.transposeAudio
      .mockRejectedValueOnce(new Error("worker unavailable"))
      .mockResolvedValueOnce(new Blob(["preview"], { type: "audio/wav" }));
    renderAudioDetail();
    await screen.findByText("track.wav");

    fireEvent.change(screen.getByLabelText(/pitch shift in semitones/i), {
      target: { value: "2" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Transpose" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("worker unavailable");

    fireEvent.click(screen.getByRole("button", { name: "Retry transpose" }));

    expect(await screen.findByLabelText("Play transposed preview")).toBeInTheDocument();
    expect(mockedApi.transposeAudio).toHaveBeenNthCalledWith(2, "track-123", 2);
  });

  it("revokes replaced preview URLs and revokes the active URL on unmount", async () => {
    vi.mocked(URL.createObjectURL)
      .mockReturnValueOnce("blob:first-preview")
      .mockReturnValueOnce("blob:second-preview");
    const { unmount } = renderAudioDetail();
    await screen.findByText("track.wav");
    fireEvent.change(screen.getByLabelText(/pitch shift in semitones/i), {
      target: { value: "-2" },
    });

    fireEvent.click(screen.getByRole("button", { name: "Transpose" }));
    await screen.findByLabelText("Play transposed preview");
    expect(screen.getByLabelText("Play transposed preview")).toHaveAttribute(
      "src",
      "blob:first-preview",
    );

    fireEvent.click(screen.getByRole("button", { name: "Transpose" }));
    await waitFor(() => {
      expect(screen.getByLabelText("Play transposed preview")).toHaveAttribute(
        "src",
        "blob:second-preview",
      );
    });
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:first-preview");

    unmount();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:second-preview");
  });

  it("revokes a generated preview if its request resolves after the page unmounts", async () => {
    let finishTranspose!: (blob: Blob) => void;
    mockedApi.transposeAudio.mockReturnValue(
      new Promise((resolve) => {
        finishTranspose = resolve;
      }),
    );
    const { unmount } = renderAudioDetail();
    await screen.findByText("track.wav");
    fireEvent.change(screen.getByLabelText(/pitch shift in semitones/i), {
      target: { value: "1" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Transpose" }));
    await waitFor(() => expect(mockedApi.transposeAudio).toHaveBeenCalledOnce());

    unmount();
    await act(async () => {
      finishTranspose(new Blob(["late preview"]));
    });

    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:mock-audio-preview");
  });

  it("downloads a transposed preview with a shift-specific filename", async () => {
    const clicks: HTMLAnchorElement[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      clicks.push(this);
    });
    renderAudioDetail();
    await screen.findByText("track.wav");
    fireEvent.change(screen.getByLabelText(/pitch shift in semitones/i), {
      target: { value: "-3" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Transpose" }));
    await screen.findByLabelText("Play transposed preview");

    fireEvent.click(screen.getByRole("button", { name: "Download transposed audio" }));

    expect(clicks).toHaveLength(1);
    expect(clicks[0].download).toBe("track-transpose-minus-3.wav");
    expect(clicks[0].href).toBe("blob:mock-audio-preview");
  });

  it("does not delete audio when the dialog is cancelled and navigates after confirming", async () => {
    renderAudioDetail();
    await screen.findByText("track.wav");

    fireEvent.click(screen.getByRole("button", { name: "Delete audio" }));
    const dialog = screen.getByRole("alertdialog", { name: "Delete audio?" });
    expect(dialog).toHaveTextContent("“track.wav”");
    expect(within(dialog).getByRole("button", { name: "Cancel" })).toHaveFocus();

    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(mockedApi.deleteAudio).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Delete audio" }));
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();

    mockedApi.deleteAudio.mockResolvedValue(undefined);
    fireEvent.click(screen.getByRole("button", { name: "Delete audio" }));
    fireEvent.click(
      within(screen.getByRole("alertdialog")).getByRole("button", { name: "Delete audio" }),
    );

    expect(await screen.findByText("Library destination")).toBeInTheDocument();
    expect(mockedApi.deleteAudio).toHaveBeenCalledWith("track-123");
  });

  it("shows a delete error and retries the delete action", async () => {
    mockedApi.deleteAudio
      .mockRejectedValueOnce(new Error("storage cleanup failed"))
      .mockResolvedValueOnce(undefined);
    renderAudioDetail();
    await screen.findByText("track.wav");

    fireEvent.click(screen.getByRole("button", { name: "Delete audio" }));
    fireEvent.click(
      within(screen.getByRole("alertdialog")).getByRole("button", { name: "Delete audio" }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "storage cleanup failed",
    );
    fireEvent.click(screen.getByRole("button", { name: "Retry delete" }));

    expect(await screen.findByText("Library destination")).toBeInTheDocument();
    expect(mockedApi.deleteAudio).toHaveBeenCalledTimes(2);
  });

  it("retries failed stem loading without requesting an inline original audio URL", async () => {
    const mixer = stemMixerState({
      status: "error",
      error: "Could not load the separated audio. Refresh the stems and try again.",
    });
    mockedUseStemMixer.mockReturnValue(mixer);
    renderAudioDetail();
    await screen.findByText(/Could not load the separated audio/);

    fireEvent.click(screen.getByRole("button", { name: "Refresh stems" }));
    expect(mixer.retry).toHaveBeenCalledOnce();
    expect(mockedApi.getAudioAccessUrl).not.toHaveBeenCalledWith("track-123", "inline");
  });

  it("offers stem generation again for a completed track without stem files", async () => {
    mockedApi.getAudio.mockResolvedValue(audioResponse({ stems: [] }));
    mockedUseStemMixer.mockReturnValue(stemMixerState({ status: "empty" }));
    renderAudioDetail();

    expect(await screen.findByRole("button", { name: "Generate separated stems" })).toBeInTheDocument();
    expect(screen.getByText(/Re-analyse this track/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Generate separated stems" }));
    await waitFor(() => expect(mockedApi.analyseStoredAudio).toHaveBeenCalledWith("track-123", "stems"));
  });

  it("refreshes detail while analysis is queued so generated stems appear without reload", async () => {
    const queuedAudio = audioResponse({ analysis_status: "QUEUED" });
    const completedAudio = audioResponse({ analysis_status: "COMPLETED" });
    mockedApi.getAudio
      .mockResolvedValueOnce(queuedAudio)
      .mockResolvedValueOnce(completedAudio);
    vi.useFakeTimers();
    renderAudioDetail();

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByText("Analysis is queued and will start shortly.")).toBeInTheDocument();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });

    expect(mockedApi.getAudio).toHaveBeenCalledTimes(2);
    expect(mockedUseStemMixer).toHaveBeenLastCalledWith("track-123", completedAudio.stems);
  });

  it("redirects to login after the audio API reports an expired session", async () => {
    const signOut = vi.fn().mockResolvedValue(undefined);
    mockedUseAuth.mockReturnValue({
      session: null,
      user: { id: "user-123", email: "listener@example.com" } as never,
      loading: false,
      signOut,
    });
    mockedApi.getAudio.mockRejectedValue(new ApiError("expired", 401));

    renderAudioDetail();

    expect(await screen.findByText("Login destination")).toBeInTheDocument();
    expect(signOut).toHaveBeenCalledOnce();
  });

  it("shows the chord playing at the current timestamp and updates as playback moves", async () => {
    mockedApi.getAudio.mockResolvedValue(
      audioResponse({
        analysis: analysisWithResults({
          chords: {
            status: "success",
            error: null,
            data: {
              chords: [
                { chord: "N", start_time: 0, end_time: 0.5 },
                { chord: "F#:min", start_time: 0.5, end_time: 4 },
                { chord: "A:maj/3", start_time: 4, end_time: 8 },
              ],
            },
          },
        }),
      }),
    );
    const page = renderAudioDetail();

    await screen.findByText("track.wav");
    const chordPanel = screen.getByRole("group", { name: "Current chord" });
    expect(within(chordPanel).getByText("N.C.")).toBeInTheDocument();

    mockedUseStemMixer.mockReturnValue(stemMixerState({ currentTime: 1.2 }));
    page.rerender(audioDetailTree());
    expect(within(chordPanel).getByText("F♯m")).toBeInTheDocument();
    expect(within(chordPanel).getByText("F♯ minor")).toBeInTheDocument();

    mockedUseStemMixer.mockReturnValue(stemMixerState({ currentTime: 5 }));
    page.rerender(audioDetailTree());
    expect(within(chordPanel).getByText("A/C♯")).toBeInTheDocument();
    expect(within(chordPanel).getByText("A major over C♯")).toBeInTheDocument();
  });

  it("explains when chord detection failed for the track", async () => {
    mockedApi.getAudio.mockResolvedValue(
      audioResponse({
        analysis: analysisWithResults({
          chords: { status: "failed", data: null, error: "Chord detection service timed out." },
        }),
      }),
    );
    renderAudioDetail();

    const chordPanel = await screen.findByRole("group", { name: "Current chord" });
    expect(within(chordPanel).getByText("Chord detection service timed out.")).toBeInTheDocument();
  });

  it("refreshes persisted analysis and exposes a retry after analysis fails", async () => {
    mockedApi.getAudio.mockResolvedValue(
      audioResponse({
        analysis_status: "PENDING",
        analysis: null,
      }),
    );
    mockedApi.analyseStoredAudio
      .mockRejectedValueOnce(new Error("analysis service unavailable"))
      .mockResolvedValueOnce({
        filename: "track.wav",
        duration_seconds: 180,
        sample_rate: 22050,
        results: {},
      });
    renderAudioDetail();
    await screen.findByText("track.wav");

    fireEvent.click(screen.getByRole("button", { name: "Analyse this audio" }));
    expect(await screen.findByText("analysis service unavailable")).toBeInTheDocument();
    expect(mockedApi.getAudio).toHaveBeenCalledTimes(2);

    fireEvent.click(screen.getByRole("button", { name: "Retry analysis" }));
    await waitFor(() => expect(mockedApi.analyseStoredAudio).toHaveBeenCalledTimes(2));
    expect(mockedApi.getAudio).toHaveBeenCalledTimes(3);
  });
});
