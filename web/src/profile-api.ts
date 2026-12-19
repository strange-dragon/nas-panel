export interface BirthFields {
  date: string;
  hour: number;
  gender: '男' | '女';
  sihua: 'feixing' | 'quanshu' | 'zhongzhou';
}

interface LoadedBirthProfile {
  userId: string;
  fields: BirthFields | null;
}

function record(data: unknown): data is Record<string, unknown> {
  return typeof data === 'object' && data !== null && !Array.isArray(data);
}

export function isBirthGender(value: unknown): value is BirthFields['gender'] {
  return value === '男' || value === '女';
}

export function isBirthSchool(value: unknown): value is BirthFields['sihua'] {
  return value === 'feixing' || value === 'quanshu' || value === 'zhongzhou';
}

export async function loadBirthProfile(signal: AbortSignal): Promise<LoadedBirthProfile> {
  const response = await fetch('/api/profile/birth', { signal, cache: 'no-store', credentials: 'same-origin' });
  if (!response.ok) throw new Error('读取生辰配置失败');
  const data: unknown = await response.json();
  const userId = response.headers.get('X-NAS-User-ID');
  if (!userId || !/^[0-9a-f]{64}$/.test(userId) || !record(data) || typeof data.configured !== 'boolean') {
    throw new Error('生辰配置格式无效');
  }
  // An unconfigured API response contains example values, never the user's birth.
  if (!data.configured) return { userId, fields: null };
  if (typeof data.date !== 'string' || typeof data.hour !== 'number' || !Number.isInteger(data.hour) || data.hour < 0 || data.hour > 12
      || !isBirthGender(data.gender) || !isBirthSchool(data.sihua)) throw new Error('生辰配置格式无效');
  const date = /^(\d{4})-(\d{1,2})-(\d{1,2})$/.exec(data.date);
  if (!date) throw new Error('生辰配置格式无效');
  return {
    userId,
    fields: { date: [date[1], date[2].padStart(2, '0'), date[3].padStart(2, '0')].join('-'),
      hour: data.hour, gender: data.gender, sihua: data.sihua },
  };
}

export async function saveBirthProfile(userId: string, fields: BirthFields): Promise<void> {
  const response = await fetch('/api/profile/birth', {
    method: 'PUT', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', 'X-NAS-User-ID': userId },
    body: JSON.stringify(fields),
  });
  if (response.status === 409) throw new Error('登录账号已变化，请重新打开配置');
  const data: unknown = await response.json().catch(() => null);
  if (!response.ok || !record(data) || data.ok !== true) {
    const message = record(data) && typeof data.message === 'string' ? data.message : '保存生辰配置失败';
    throw new Error(message);
  }
}
