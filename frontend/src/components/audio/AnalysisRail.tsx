import { useMemo } from "react";
import { LoaderCircle } from "lucide-react";

import { getChordError, getChordSegments } from "../../lib/chords";
import { formatDateTime } from "../../lib/format";
import { formatKeyFull, formatKeyShort } from "../../lib/music";
import type { AudioDetailResponse } from "../../services/api";
import { CurrentChord } from "./CurrentChord";
import { ALERT_ACTION, EYEBROW, PRIMARY_BUTTON } from "./styles";

interface AnalysisRailProps {
  audio: AudioDetailResponse;
  /** Playback position of the stem mix, used to resolve the current chord. */
  currentTime: number;
  isAnalyzing: boolean;
  analysisError: string;
  onAnalyse: (analyzer?: "stems") => void;
}

export function AnalysisRail({ audio, currentTime, isAnalyzing, analysisError, onAnalyse }: AnalysisRailProps) {
  const { analysis, analysis_status: status } = audio;
  const bpm = analysis?.bpm ?? null;
  const musicalKey = analysis?.musical_key ?? null;
  const mode = analysis?.mode ?? null;
  const canGenerateStems =
    audio.stems.length === 0 &&
    status !== "QUEUED" &&
    status !== "PROCESSING" &&
    status !== "FAILED" &&
    status !== "PENDING";
  const canAnalyse =
    (status === "PENDING" || status === "FAILED" || canGenerateStems) &&
    !analysisError;
  const chordSegments = useMemo(() => getChordSegments(analysis?.results), [analysis?.results]);
  const chordError = getChordError(analysis?.results);

  return (
    <aside
      aria-labelledby="song-analysis-heading"
      className="flex flex-col gap-6 border-t border-line bg-panel-accent p-5 sm:p-7 lg:border-l lg:border-t-0"
    >
      <h2 id="song-analysis-heading" className={EYEBROW}>
        Inside the sound
      </h2>

      <dl className="m-0 grid grid-cols-2 gap-6 sm:gap-9">
        <div className="min-w-0">
          <dt className="text-[11px] text-muted">Tempo</dt>
          <dd className="m-0 mt-2.5 flex items-baseline gap-1.5">
            <span className="font-mono text-[28px] leading-none text-ink sm:text-[32px]">
              {bpm === null ? "—" : Math.round(bpm)}
            </span>
            {bpm !== null && <span className="font-mono text-[10px] text-subtle">BPM</span>}
          </dd>
        </div>
        <div className="min-w-0">
          <dt className="text-[11px] text-muted">Scale / Key</dt>
          <dd className="m-0 mt-2.5">
            <span className="block truncate font-mono text-[28px] leading-none text-ink sm:text-[32px]">
              {musicalKey ? formatKeyShort(musicalKey, mode) : "—"}
            </span>
            {musicalKey && (
              <span className="mt-2 block truncate text-[10px] text-subtle">
                {formatKeyFull(musicalKey, mode)}
              </span>
            )}
          </dd>
        </div>
      </dl>

      {analysis && (
        <CurrentChord
          segments={chordSegments}
          currentTime={currentTime}
          unavailableMessage={chordError ?? "No chord data for this track."}
        />
      )}

      {(status === "PENDING" || status === "QUEUED" || status === "PROCESSING" || status === "FAILED" || isAnalyzing || analysisError || canAnalyse) && (
        <div className="flex flex-col items-start gap-3 text-xs">
          {status === "PENDING" && !isAnalyzing && (
            <p role="status" className="m-0 text-muted">This track has not been analysed yet.</p>
          )}
          {status === "QUEUED" && (
            <p role="status" className="m-0 text-muted">Analysis is queued and will start shortly.</p>
          )}
          {status === "PROCESSING" && (
            <p role="status" className="m-0 text-muted">Analysis is currently processing.</p>
          )}
          {isAnalyzing && (
            <p role="status" className="m-0 flex items-center gap-2 text-muted">
              <LoaderCircle className="h-3.5 w-3.5 animate-spin text-accent" aria-hidden="true" />
              Analysing this audio file...
            </p>
          )}
          {status === "FAILED" && (
            <p role="alert" className="m-0 text-danger">
              {analysis?.error_message ?? "Analysis failed."}
            </p>
          )}
          {analysisError && (
            <div role="alert" className="flex flex-col items-start gap-2">
              <p className="m-0 text-danger">{analysisError}</p>
              <button
                type="button"
                onClick={() => onAnalyse(canGenerateStems ? "stems" : undefined)}
                disabled={isAnalyzing}
                className={ALERT_ACTION}
              >
                Retry analysis
              </button>
            </div>
          )}
          {canAnalyse && (
            <button
              type="button"
              onClick={() => onAnalyse(canGenerateStems ? "stems" : undefined)}
              disabled={isAnalyzing}
              className={`${PRIMARY_BUTTON} px-4 py-2 text-xs`}
            >
              {isAnalyzing
                ? "Analysing..."
                : status === "FAILED"
                  ? "Retry analysis"
                  : canGenerateStems
                    ? "Generate separated stems"
                    : "Analyse this audio"}
            </button>
          )}
        </div>
      )}

      {analysis && (
        <div className="mt-auto flex flex-col gap-2 border-t border-line/70 pt-4 text-[10px] text-subtle">
          {analysis.status === "PARTIAL" && (
            <p role="status" className="m-0 text-warn">Some analyzers did not complete successfully.</p>
          )}
          <p className="m-0 font-mono">Analysed: {formatDateTime(analysis.created_at)}</p>
        </div>
      )}
    </aside>
  );
}
