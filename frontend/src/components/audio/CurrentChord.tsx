import { useMemo } from "react";

import { describeChord, findChordIndexAt } from "../../lib/chords";
import { formatClock } from "../../lib/format";
import type { ChordSegment } from "../../services/api";

interface CurrentChordProps {
  segments: ChordSegment[];
  /** Playback position of the synchronized stem mix, in seconds. */
  currentTime: number;
  /** Message shown when there is no chord timeline (e.g. the chord analyzer failed). */
  unavailableMessage: string;
}

export function CurrentChord({ segments, currentTime, unavailableMessage }: CurrentChordProps) {
  const hasTimeline = segments.length > 0;
  const index = hasTimeline ? findChordIndexAt(segments, currentTime) : -1;
  const label = useMemo(
    () => (index === -1 ? null : describeChord(segments[index].chord)),
    [index, segments],
  );

  const short = !hasTimeline ? "—" : label ? label.short : "N.C.";
  const full = !hasTimeline ? null : label ? label.full : "No chord";

  return (
    <div
      role="group"
      aria-labelledby="current-chord-label"
      className="flex flex-col gap-[3px] border-t border-line pt-5"
    >
      <div className="flex items-center justify-between gap-3">
        <span id="current-chord-label" className="text-[11px] text-muted">
          Current chord
        </span>
        {hasTimeline && (
          <span className="font-mono text-[10px] tracking-[0.1em] text-accent">
            <span className="sr-only">at </span>
            {formatClock(currentTime)}
          </span>
        )}
      </div>

      <div className="mt-1.5 flex min-w-0 items-baseline gap-3">
        <span
          key={index}
          className={`truncate font-mono text-[28px] leading-none sm:text-[30px] ${
            hasTimeline ? "animate-chord-in text-accent motion-reduce:animate-none" : "text-ink"
          }`}
        >
          {short}
        </span>
        {full && <span className="truncate text-[11px] text-muted">{full}</span>}
      </div>

      <p className="m-0 mt-2 text-[10px] text-muted">
        {hasTimeline ? "Updates as the audio plays" : unavailableMessage}
      </p>
    </div>
  );
}
