import { fireEvent, render, screen } from "@testing-library/react";
import type { ComponentProps } from "react";
import { describe, expect, it, vi } from "vitest";

import { StemMixer } from "./StemMixer";
import type { AudioStem } from "../../services/api";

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

function renderMixer(overrides: Partial<ComponentProps<typeof StemMixer>> = {}) {
  const props: ComponentProps<typeof StemMixer> = {
    stems,
    analysisStatus: "COMPLETED",
    status: "ready",
    error: "",
    volumes: { "vocals-id": 100, "drums-id": 100 },
    mutedStems: { "vocals-id": false, "drums-id": false },
    onVolumeChange: vi.fn(),
    onToggleMute: vi.fn(),
    onReset: vi.fn(),
    onRetry: vi.fn(),
    isExporting: false,
    exportError: "",
    onDownloadMix: vi.fn(),
    ...overrides,
  };
  return { ...render(<StemMixer {...props} />), props };
}

describe("StemMixer", () => {
  it("renders independent controls for each available stem", () => {
    const { props } = renderMixer();

    expect(screen.getByRole("slider", { name: "Vocals volume" })).toHaveValue("100");
    expect(screen.getByRole("slider", { name: "Drums volume" })).toHaveValue("100");

    fireEvent.change(screen.getByRole("slider", { name: "Vocals volume" }), {
      target: { value: "45" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Mute vocals" }));

    expect(props.onVolumeChange).toHaveBeenCalledWith("vocals-id", 45);
    expect(props.onToggleMute).toHaveBeenCalledWith("vocals-id");
    expect(props.onVolumeChange).not.toHaveBeenCalledWith("drums-id", expect.any(Number));
  });

  it("offers the mix export only when ready and shows export feedback", () => {
    const { props, rerender } = renderMixer();
    fireEvent.click(screen.getByRole("button", { name: "Download mix (WAV)" }));
    expect(props.onDownloadMix).toHaveBeenCalledOnce();
    rerender(<StemMixer {...props} isExporting />);
    expect(screen.getByRole("button", { name: "Exporting mix..." })).toBeDisabled();
    rerender(<StemMixer {...props} exportError="Could not export" />);
    expect(screen.getByRole("alert")).toHaveTextContent("Could not export");
    rerender(<StemMixer {...props} status="loading" />);
    expect(screen.queryByRole("button", { name: "Download mix (WAV)" })).not.toBeInTheDocument();
  });

  it("disables reset until the stems are ready and shows loading or empty guidance", () => {
    const { rerender, props } = renderMixer({ status: "loading" });
    expect(screen.getByRole("status")).toHaveTextContent("Loading separated stems");
    expect(screen.getByRole("button", { name: "Reset mix" })).toBeDisabled();

    rerender(<StemMixer {...props} status="empty" analysisStatus="PENDING" />);
    expect(screen.getByRole("status")).toHaveTextContent("Analyse this track");
  });

  it("surfaces loading errors and retries them", () => {
    const { props } = renderMixer({
      status: "error",
      error: "Could not load the separated audio.",
    });

    expect(screen.getByRole("alert")).toHaveTextContent("Could not load the separated audio");
    fireEvent.click(screen.getByRole("button", { name: "Refresh stems" }));
    expect(props.onRetry).toHaveBeenCalledOnce();
  });
});
