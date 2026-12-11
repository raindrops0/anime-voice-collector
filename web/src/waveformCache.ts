export interface WaveformData {
  window_start: number;
  window_end: number;
  peaks: number[];
}

const WAVE_CACHE = new Map<string, WaveformData>();

export function getCachedWaveform(key: string): WaveformData | undefined {
  return WAVE_CACHE.get(key);
}

export function cacheWaveform(key: string, data: WaveformData) {
  if (WAVE_CACHE.size > 120) {
    const first = WAVE_CACHE.keys().next().value;
    if (first !== undefined) WAVE_CACHE.delete(first);
  }
  WAVE_CACHE.set(key, data);
}

export function clearWaveformCache() {
  WAVE_CACHE.clear();
}
