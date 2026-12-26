/** Normalize the existing Panel weather payload at the card boundary. */
type ForecastDay = {
  day: string;
  cond: string | null;
  hi: number | null;
  lo: number | null;
};

export type WeatherCardData = {
  city: string | null;
  temp: number | null;
  cond: string | null;
  humidity: number | null;
  aqi: number | null;
  high: number | null;
  low: number | null;
  updated: string | null;
  updated_at?: number;
  forecast: ForecastDay[];
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function text(value: unknown): string | null {
  return typeof value === 'string' && value.trim() !== '' ? value : null;
}

function condition(value: unknown): string | null {
  return value === '—' ? null : text(value);
}

function metric(value: unknown, min = -Infinity, max = Infinity): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value >= min && value <= max ? value : null;
}

export function readWeatherCard(value: unknown): WeatherCardData | null {
  if (!isRecord(value)) return null;
  const forecast: ForecastDay[] = [];
  if (Array.isArray(value.forecast)) {
    for (const entry of value.forecast.slice(0, 7) as unknown[]) {
      if (!isRecord(entry)) continue;
      const day = text(entry.day);
      const cond = condition(entry.cond);
      const hi = metric(entry.hi);
      const lo = metric(entry.lo);
      if (day !== null && (cond !== null || hi !== null || lo !== null)) forecast.push({ day, cond, hi, lo });
    }
  }
  const weather = {
    city: text(value.city), temp: metric(value.temp), cond: condition(value.cond),
    humidity: metric(value.humidity, 0, 100), aqi: metric(value.aqi, 0),
    high: metric(value.high), low: metric(value.low), updated: text(value.updated), forecast,
    ...(metric(value.updated_at,0,4102444800) != null ? {updated_at: metric(value.updated_at,0,4102444800)!} : {}),
  };
  return weather.forecast.length > 0 || weather.temp !== null || weather.cond !== null
    || weather.humidity !== null || weather.aqi !== null || weather.high !== null || weather.low !== null
    ? weather : null;
}

export function formatWeatherMetric(value: number | null, suffix = ''): string {
  return value === null ? '—' : String(value) + suffix;
}
