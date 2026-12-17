const RING_SIZE = 8192;
const RING_MASK = RING_SIZE - 1;
const WINDOW_SIZE = 2048;

class PitchCompensatorProcessor extends AudioWorkletProcessor {
  static get parameterDescriptors() {
    return [
      {
        name: "pitchFactor",
        defaultValue: 1,
        minValue: 0.25,
        maxValue: 4,
        automationRate: "k-rate",
      },
    ];
  }

  constructor() {
    super();
    this.rings = [];
    this.writeIndex = 0;
    this.phasor = 0;
    this.smoothedPitch = 1;
  }

  _ensureChannels(channelCount) {
    while (this.rings.length < channelCount) {
      this.rings.push(new Float32Array(RING_SIZE));
    }
  }

  _readInterpolated(ring, readPos) {
    const idx0 = Math.floor(readPos) & RING_MASK;
    const idx1 = (idx0 + 1) & RING_MASK;
    const frac = readPos - Math.floor(readPos);
    return ring[idx0] * (1 - frac) + ring[idx1] * frac;
  }

  process(inputs, outputs, parameters) {
    const input = inputs[0];
    const output = outputs[0];
    if (!output || output.length === 0) return true;

    const channelCount = output.length;
    const frameCount = output[0].length;
    this._ensureChannels(channelCount);

    const targetPitch = parameters.pitchFactor[0] ?? 1;

    for (let i = 0; i < frameCount; i += 1) {
      this.smoothedPitch += 0.002 * (targetPitch - this.smoothedPitch);
      const bypass = Math.abs(this.smoothedPitch - 1) < 0.001;

      const phaseInc = (1 - this.smoothedPitch) / WINDOW_SIZE;
      let nextPhasor = this.phasor + phaseInc;
      nextPhasor -= Math.floor(nextPhasor);
      this.phasor = nextPhasor;

      const phaseA = this.phasor;
      const phaseB = (phaseA + 0.5) % 1;
      const delayA = phaseA * WINDOW_SIZE + 1;
      const delayB = phaseB * WINDOW_SIZE + 1;

      const sinA = Math.sin(Math.PI * phaseA);
      const sinB = Math.sin(Math.PI * phaseB);
      const gainA = sinA * sinA;
      const gainB = sinB * sinB;

      for (let ch = 0; ch < channelCount; ch += 1) {
        const ring = this.rings[ch];
        const inSample = input && input[ch] ? input[ch][i] : 0;
        ring[this.writeIndex] = inSample;

        if (bypass) {
          output[ch][i] = inSample;
        } else {
          const posA = this.writeIndex - delayA;
          const posB = this.writeIndex - delayB;
          const sampleA = this._readInterpolated(ring, posA);
          const sampleB = this._readInterpolated(ring, posB);
          output[ch][i] = sampleA * gainA + sampleB * gainB;
        }
      }

      this.writeIndex = (this.writeIndex + 1) & RING_MASK;
    }

    return true;
  }
}

registerProcessor("pitch-compensator-processor", PitchCompensatorProcessor);
