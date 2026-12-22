export interface BirthFields {
  date: string;
  hour: number;
  gender: '男' | '女';
  sihua: 'feixing' | 'quanshu' | 'zhongzhou';
}

export type ProviderSelection={provider_mode:'registered';provider_id:string;provider_revision:number}|{provider_mode:'deployment'};
export type ZiweiProvider={id:string;revision:number;name:string};
interface LoadedBirthProfile {
  userId: string;
  fields: BirthFields | null;
  provider?:ProviderSelection;
}

export async function loadZiweiProviders(userId:string,signal:AbortSignal):Promise<{providers:ZiweiProvider[];deploymentAvailable:boolean}> {
  const r=await fetch('/api/profile/ziwei-providers',{signal,cache:'no-store',credentials:'same-origin',headers:{'X-NAS-User-ID':userId}});
  const data:unknown=await r.json();
  if(!r.ok||r.headers.get('X-NAS-User-ID')!==userId||!record(data)||typeof data.deployment_available!=='boolean'||!Array.isArray(data.providers)
    ||!data.providers.every(p=>record(p)&&typeof p.id==='string'&&/^[a-f0-9]{32}$/.test(p.id)&&typeof p.name==='string'
      &&typeof p.revision==='number'&&Number.isSafeInteger(p.revision)&&p.revision>0))throw new Error('读取紫微服务列表失败');
  return {providers:data.providers as ZiweiProvider[],deploymentAvailable:data.deployment_available};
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
  const provider:ProviderSelection|undefined=data.provider_mode==='registered'&&typeof data.provider_id==='string'
    &&/^[a-f0-9]{32}$/.test(data.provider_id)&&typeof data.provider_revision==='number'&&Number.isSafeInteger(data.provider_revision)
    &&data.provider_revision>0?{provider_mode:'registered',provider_id:data.provider_id,provider_revision:data.provider_revision}
    : data.provider_mode==='deployment'?{provider_mode:'deployment'}:undefined;
  return {
    userId,...(provider?{provider}:{}),
    fields: { date: [date[1], date[2].padStart(2, '0'), date[3].padStart(2, '0')].join('-'),
      hour: data.hour, gender: data.gender, sihua: data.sihua },
  };
}

export async function saveBirthProfile(userId: string, fields: BirthFields, provider?:ProviderSelection): Promise<void> {
  const response = await fetch('/api/profile/birth', {
    method: 'PUT', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', 'X-NAS-User-ID': userId },
    body: JSON.stringify({...fields,...provider}),
  });
  if (response.status === 409) throw new Error('登录账号已变化，请重新打开配置');
  const data: unknown = await response.json().catch(() => null);
  if (!response.ok || !record(data) || data.ok !== true) {
    const message = record(data) && typeof data.message === 'string' ? data.message : '保存生辰配置失败';
    throw new Error(message);
  }
}
