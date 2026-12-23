import { AudioWaveform, Download, LoaderCircle, Drum, Guitar, Mic, RotateCcw, Volume2, VolumeX, type LucideIcon } from "lucide-react";

import type { AnalysisStatus, AudioStem } from "../../services/api";
import { RangeSlider } from "../ui/RangeSlider";
import { PanelCard } from "./PanelCard";
import { ALERT_ACTION, SECONDARY_BUTTON, TEXT_BUTTON } from "./styles";

const STEM_PRESENTATION: Record<string, { label: string; icon: LucideIcon }> = {
  vocals: { label: "Vocals", icon: Mic },
  drums: { label: "Drums", icon: Drum },
  bass: { label: "Bass", icon: Guitar },
  other: { label: "Other", icon: AudioWaveform },
};

interface StemMixerProps {
  stems: AudioStem[];
  analysisStatus: AnalysisStatus;
  status: "empty" | "loading" | "ready" | "error";
  error: string;
  volumes: Record<string, number>;
  mutedStems: Record<string, boolean>;
  onVolumeChange: (stemId: string, volume: number) => void;
  onToggleMute: (stemId: string) => void;
  onReset: () => void;
  onRetry: () => void;
  isExporting: boolean;
  exportError: string;
  onDownloadMix: () => void;
  className?: string;
}

export function StemMixer({
  stems,
  analysisStatus,
  status,
  error,
  volumes,
  mutedStems,
  onVolumeChange,
  onToggleMute,
  onReset,
  onRetry,
  isExporting,
  exportError,
  onDownloadMix,
  className = "",
}: StemMixerProps) {
  const ready = status === "ready";

  return (
    <PanelCard
      title="Stem mixer"
      headingId="stem-mixer-heading"
      describedBy={ready ? "stem-mixer-note" : undefined}
      className={className}
      aside={
        <button
          type="button"
          onClick={onReset}
          disabled={!ready}
          className={`${TEXT_BUTTON} inline-flex items-center gap-1.5`}
        >
          <RotateCcw className="h-3 w-3" aria-hidden="true" />
          Reset mix
        </button>
      }
    >
      {status === "loading" && (
        <p role="status" className="m-0 text-xs text-muted">
          Loading separated stems...
        </p>
      )}

      {status === "error" && (
        <div role="alert" className="flex flex-col items-start gap-2 text-xs">
          <p className="m-0 text-danger">{error}</p>
          <button type="button" onClick={onRetry} className={ALERT_ACTION}>
            Refresh stems
          </button>
        </div>
      )}

      {status === "empty" && (
        <p role="status" className="m-0 text-xs text-muted">
          {analysisStatus === "QUEUED" || analysisStatus === "PROCESSING"
            ? "Separated stems will appear when analysis finishes."
            : analysisStatus === "PENDING" || analysisStatus === "FAILED"
              ? "No separated stems are available yet. Analyse this track to generate the mix."
              : "No separated stems are available. Re-analyse this track to generate the mix."}
        </p>
      )}

      {ready && (
        <>
          <ul className="m-0 flex list-none flex-col gap-[19px] p-0">
            {stems.map((stem) => {
              const presentation = STEM_PRESENTATION[stem.name.toLowerCase()] ?? {
                label: stem.name,
                icon: AudioWaveform,
              };
              const Icon = presentation.icon;
              const level = volumes[stem.id] ?? 100;
              const muted = mutedStems[stem.id] ?? false;
              const MuteIcon = muted ? VolumeX : Volume2;

              return (
                <li
                  key={stem.id}
                  className="grid grid-cols-[minmax(72px,88px)_minmax(0,1fr)_40px_28px] items-center gap-3"
                >
                  <span className="flex min-w-0 items-center gap-2 text-xs text-ink">
                    <Icon className="h-3.5 w-3.5 shrink-0 text-muted" aria-hidden="true" />
                    <span className="truncate">{presentation.label}</span>
                  </span>
                  <RangeSlider
                    aria-label={`${presentation.label} volume`}
                    min={0}
                    max={100}
                    value={level}
                    onValueChange={(nextLevel) => onVolumeChange(stem.id, nextLevel)}
                  />
                  <span className="text-right font-mono text-[10px] text-accent">
                    {level}%
                  </span>
                  <button
                    type="button"
                    onClick={() => onToggleMute(stem.id)}
                    aria-label={`${muted ? "Unmute" : "Mute"} ${presentation.label.toLowerCase()}`}
                    aria-pressed={muted}
                    className="flex h-7 w-7 items-center justify-center rounded border border-line text-muted transition-colors hover:border-field-line-hover hover:text-ink"
                  >
                    <MuteIcon className="h-3.5 w-3.5" aria-hidden="true" />
                  </button>
                </li>
              );
            })}
          </ul>

          <div className="flex flex-col gap-2">
            <button
              type="button"
              onClick={onDownloadMix}
              disabled={isExporting}
              className={`${SECONDARY_BUTTON} w-full px-4 py-2.5 text-xs font-semibold`}
            >
              {isExporting ? (
                <LoaderCircle className="h-4 w-4 animate-spin" aria-hidden="true" />
              ) : (
                <Download className="h-4 w-4 text-muted" aria-hidden="true" />
              )}
              {isExporting ? "Exporting mix..." : "Download mix (WAV)"}
            </button>
            <p className="m-0 text-[11px] text-subtle">
              Exports the full track with current stem levels at original speed, independent of player volume.
            </p>
            {exportError && <p role="alert" className="m-0 text-xs text-danger">{exportError}</p>}
          </div>

          <p id="stem-mixer-note" className="m-0 mt-auto text-[11px] text-subtle">
            All stems start at 100% to compare the separated mix. Separation artifacts may prevent an exact match to the original.
          </p>
        </>
      )}

    </PanelCard>
  );
}
