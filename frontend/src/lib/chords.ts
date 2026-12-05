import type { AnalyserResult, ChordSegment } from "../services/api";
import { transposeNote, withMusicalSymbols } from "./music";

const NO_CHORD_LABELS = new Set(["N", "X", ""]);

/** Harte chord qualities → compact symbol and spoken name. */
const QUALITY_LABELS: Record<string, { short: string; full: string }> = {
  maj: { short: "", full: "major" },
  min: { short: "m", full: "minor" },
  "5": { short: "5", full: "power chord" },
  "7": { short: "7", full: "dominant 7th" },
  maj7: { short: "maj7", full: "major 7th" },
  min7: { short: "m7", full: "minor 7th" },
  minmaj7: { short: "m(maj7)", full: "minor-major 7th" },
  maj6: { short: "6", full: "major 6th" },
  min6: { short: "m6", full: "minor 6th" },
  "9": { short: "9", full: "dominant 9th" },
  maj9: { short: "maj9", full: "major 9th" },
  min9: { short: "m9", full: "minor 9th" },
  dim: { short: "dim", full: "diminished" },
  dim7: { short: "dim7", full: "diminished 7th" },
  hdim7: { short: "m7♭5", full: "half-diminished" },
  aug: { short: "aug", full: "augmented" },
  sus2: { short: "sus2", full: "suspended 2nd" },
  sus4: { short: "sus4", full: "suspended 4th" },
};

/** Common non-Harte shorthands mapped onto Harte qualities ("Am" → "min"). */
const QUALITY_ALIASES: Record<string, string> = {
  "": "maj",
  m: "min",
  m7: "min7",
  m6: "min6",
  m9: "min9",
  "6": "maj6",
};

/** Harte bass intervals → semitones above the root. */
const INTERVAL_SEMITONES: Record<string, number> = {
  "1": 0, b2: 1, "2": 2, b3: 3, "3": 4, "4": 5, "#4": 6, b5: 6,
  "5": 7, "#5": 8, b6: 8, "6": 9, bb7: 9, b7: 10, "7": 11,
};

export interface ChordLabel {
  /** Compact symbol for large display, e.g. "F♯m", "A/C♯". */
  short: string;
  /** Readable name, e.g. "F♯ minor", "A major over C♯". */
  full: string;
}

function resolveBass(root: string, bass: string): string | null {
  if (/^[A-G][#b]?$/.test(bass)) return bass;
  const semitones = INTERVAL_SEMITONES[bass];
  return semitones === undefined ? null : transposeNote(root, semitones);
}

/** Converts a chord label to display strings. Returns null for "no chord" labels. */
export function describeChord(label: string): ChordLabel | null {
  const trimmed = label.trim();
  if (NO_CHORD_LABELS.has(trimmed)) return null;

  const [main, bass] = trimmed.split("/");
  const match = /^([A-G][#b]?):?(.*)$/.exec(main);
  if (!match) return { short: withMusicalSymbols(trimmed), full: trimmed };

  const [, root, rawQuality] = match;
  const quality = QUALITY_ALIASES[rawQuality] ?? rawQuality;
  const known = QUALITY_LABELS[quality];
  const rootSymbol = withMusicalSymbols(root);

  let short = `${rootSymbol}${known ? known.short : rawQuality}`;
  let full = `${rootSymbol} ${known ? known.full : rawQuality}`.trim();

  if (bass) {
    const bassNote = resolveBass(root, bass);
    if (bassNote) {
      const bassSymbol = withMusicalSymbols(bassNote);
      short += `/${bassSymbol}`;
      full += ` over ${bassSymbol}`;
    }
  }

  return { short, full };
}

function isChordSegment(value: unknown): value is ChordSegment {
  if (typeof value !== "object" || value === null) return false;
  const segment = value as Record<string, unknown>;
  return (
    typeof segment.chord === "string" &&
    typeof segment.start_time === "number" &&
    typeof segment.end_time === "number" &&
    Number.isFinite(segment.start_time) &&
    Number.isFinite(segment.end_time) &&
    segment.end_time > segment.start_time
  );
}

/** Extracts a sorted, validated chord timeline from persisted analyzer results. */
export function getChordSegments(
  results: Record<string, AnalyserResult> | null | undefined,
): ChordSegment[] {
  const result = results?.chords;
  if (result?.status !== "success") return [];
  const raw = result.data?.chords;
  if (!Array.isArray(raw)) return [];
  return raw.filter(isChordSegment).sort((a, b) => a.start_time - b.start_time);
}

export function getChordError(
  results: Record<string, AnalyserResult> | null | undefined,
): string | null {
  const result = results?.chords;
  if (result?.status !== "failed") return null;
  return result.error ?? "Chord detection failed.";
}

/** Binary search for the segment playing at `time`. Returns its index or -1 (gap / out of range). */
export function findChordIndexAt(segments: ChordSegment[], time: number): number {
  let low = 0;
  let high = segments.length - 1;
  let candidate = -1;

  while (low <= high) {
    const mid = (low + high) >> 1;
    if (segments[mid].start_time <= time) {
      candidate = mid;
      low = mid + 1;
    } else {
      high = mid - 1;
    }
  }

  return candidate !== -1 && time < segments[candidate].end_time ? candidate : -1;
}
