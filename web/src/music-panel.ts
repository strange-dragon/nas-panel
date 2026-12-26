/** Runtime contract for the music section of /api/panel.
 *
 * The dashboard receives this object from either polling or WebSocket. Keep the
 * parser here so malformed/partial provider payloads cannot reach widgets as
 * apparently live queue or lyrics data.
 */
export type MusicPanelRow = {
  id?: string | number;
  title?: string;
  name?: string;
  album?: string;
  artist?: string;
  image_url?: string;
  img?: string;
  current?: boolean;
  playing?: boolean;
  duration?: string | number;
  text?: string;
  translation?: string;
  timing?: PlaybackTiming;
  startMs?: number;
};

export type MusicPanelInstance = {
  id: string;
  name: string;
  url: string;
  state: string;
  adapter_id?: 'webmusic' | 'opensubsonic';
  revision?: number;
  now_state: string;
  now: MusicPanelRow | null;
  queue_state: string;
  queue: MusicPanelRow[];
  queue_total?: number;
  lyrics_state: string;
  lyrics_total?: number;
  lyrics_ref?: string;
  lyrics: MusicPanelRow[];
  albums_state: string;
  albums: MusicPanelRow[];
};

export type MusicPanelData = { instances: MusicPanelInstance[] };

const MAX_TEXT = 4_096;
const MAX_ROWS = 300;

function object(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function text(value: unknown, max = MAX_TEXT): string | undefined {
  return typeof value === 'string' && value.length <= max ? value : undefined;
}

function scalar(value: unknown): string | number | undefined {
  if (typeof value === 'string' && value.length <= MAX_TEXT) return value;
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined;
}

function bool(value: unknown): boolean | undefined {
  return typeof value === 'boolean' ? value : undefined;
}

function nonNegativeInteger(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : undefined;
}

export type PlaybackTiming = { position: number; duration: number; sample_ms: number };
export function readTiming(value: unknown): PlaybackTiming | undefined {
  if (!object(value)) return;
  const { position, duration, sample_ms } = value;
  if (typeof position !== 'number' || typeof duration !== 'number' || !Number.isFinite(position)
      || !Number.isFinite(duration) || duration <= 0 || duration > 604800 || position < 0 || position > duration
      || typeof sample_ms !== 'number' || !Number.isSafeInteger(sample_ms) || sample_ms <= 0) return;
  return {position, duration, sample_ms};
}

// Never keep marching after the last observation; fall back to sampled position on clock skew.
export function playbackPosition(t: PlaybackTiming, playing: boolean, now: number): number {
  const age = now - t.sample_ms;
  return Math.min(t.duration, t.position + (playing && age >= 0 && age <= 120000 ? Math.min(age, 8000) / 1000 : 0));
}

export function currentLyric(lines: readonly {startMs?: number}[], position: number | null): number {
  if (position === null || !Number.isFinite(position)) return -1;
  let current = -1, latest = -1;
  lines.forEach((line, index) => {
    const ms = line?.startMs;
    if (typeof ms === 'number' && Number.isSafeInteger(ms) && ms >= 0 && ms <= position * 1000 && ms >= latest) {
      current = index; latest = ms;
    }
  });
  return current;
}

function row(value: unknown): MusicPanelRow | null {
  if (!object(value)) return null;
  const result: MusicPanelRow = {};
  const id = scalar(value.id);
  const title = text(value.title, 512);
  const name = text(value.name, 512);
  const album = text(value.album, 512);
  const artist = text(value.artist, 512);
  const imageUrl = text(value.image_url, 2_048);
  const img = text(value.img, 2_048);
  const duration = scalar(value.duration);
  const lyricText = text(value.text);
  const translation = text(value.translation);
  const timing = readTiming(value.timing);
  if (timing) result.timing = timing;
  if (id !== undefined) result.id = id;
  if (title !== undefined) result.title = title;
  if (name !== undefined) result.name = name;
  if (album !== undefined) result.album = album;
  if (artist !== undefined) result.artist = artist;
  if (imageUrl !== undefined) result.image_url = imageUrl;
  if (img !== undefined) result.img = img;
  if (bool(value.current) !== undefined) result.current = value.current as boolean;
  if (bool(value.playing) !== undefined) result.playing = value.playing as boolean;
  if (duration !== undefined) result.duration = duration;
  if (lyricText !== undefined) result.text = lyricText;
  if (translation !== undefined) result.translation = translation;
  const startMs = nonNegativeInteger(value.startMs);
  if (startMs !== undefined && startMs <= 86_400_000) result.startMs = startMs;
  return Object.keys(result).length ? result : null;
}

function state(value: unknown): string {
  return typeof value === 'string' && value.length > 0 && value.length <= 64 ? value : 'unavailable';
}

function rows(value: unknown, sectionState: string, allowPartial = false): MusicPanelRow[] {
  if (!(sectionState === 'ready' || (allowPartial && sectionState === 'partial')) || !Array.isArray(value)) return [];
  return value.slice(0, MAX_ROWS).map(row).filter((item): item is MusicPanelRow => item !== null);
}

function instance(value: unknown): MusicPanelInstance | null {
  if (!object(value)) return null;
  const id = text(value.id, 256);
  const name = text(value.name, 256);
  const url = text(value.url, 2_048);
  const overallState = state(value.state);
  if (!id || !name) return null;
  const nowState = state(value.now_state);
  const queueState = state(value.queue_state);
  const lyricsState = state(value.lyrics_state);
  const albumsState = state(value.albums_state);
  const rawNow = nowState === 'ready' ? row(value.now) : null;
  return {
    id,
    name,
    url: url || '',
    state: overallState,
    ...(value.adapter_id === 'webmusic' || value.adapter_id === 'opensubsonic' ? {adapter_id: value.adapter_id} : {}),
    ...(nonNegativeInteger(value.revision) !== undefined ? {revision: value.revision as number} : {}),
    now_state: nowState,
    now: rawNow,
    queue_state: queueState,
    queue: rows(value.queue, queueState),
    ...(nonNegativeInteger(value.queue_total) !== undefined ? {queue_total: value.queue_total as number} : {}),
    lyrics_state: lyricsState,
    lyrics: rows(value.lyrics, lyricsState),
    ...(lyricsState === 'ready' && nonNegativeInteger(value.lyrics_total) !== undefined && (value.lyrics_total as number) <= 100000
      ? {lyrics_total:value.lyrics_total as number,
         ...(typeof value.lyrics_ref==='string'&&/^[a-f0-9]{64}$/.test(value.lyrics_ref)?{lyrics_ref:value.lyrics_ref}:{})} : {}),
    albums_state: albumsState,
    // OpenSubsonic validates each album independently and marks a mixed result partial.
    albums: rows(value.albums, albumsState, true),
  };
}

/** Return a safe live panel value, or null when the top-level contract is invalid. */
export function normalizeMusicPanel(value: unknown): MusicPanelData | null {
  if (!object(value) || !Array.isArray(value.instances)) return null;
  const instances = value.instances.map(instance).filter((item): item is MusicPanelInstance => item !== null);
  return { instances };
}
