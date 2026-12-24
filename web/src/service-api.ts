export interface HealthStatus {
  state: string;
  status_code: number | null;
  checked_at: number | null;
  last_success_at?: number | null;
  error: string | null;
  last_probe?: HealthStatus;
  last_collection?: HealthStatus | null;
}

export interface ServiceRecord {
  id: string;
  revision: number;
  config_revision?: number;
  sso_revision?: number;
  favorite?: boolean;
  name: string;
  icon: string;
  adapter_id: string;
  url: string;
  base_url?: string;
  public_url: string | null;
  visibility: 'admin' | 'members' | 'groups';
  allowed_groups?: string[];
  credential_mode: 'per-user' | 'shared';
  credentials_configured: boolean;
  browser_bridge?: boolean;
  health: HealthStatus;
  settings?: Record<string, unknown>;
}

// Old servers reported only one revision, shared by config and business data.
export function configRevision(service: Pick<ServiceRecord,'config_revision'|'revision'>): number {
  return service.config_revision ?? service.revision;
}

export function ssoRevision(service: Pick<ServiceRecord,'sso_revision'|'config_revision'|'revision'>): number {
  return service.sso_revision ?? configRevision(service);
}

export interface ServiceUpdate {
  name: string;
  base_url: string;
  public_url: string | null;
  adapter_id: string;
  visibility: ServiceRecord['visibility'];
  credential_mode: ServiceRecord['credential_mode'];
  settings: Record<string, unknown>;
  allowed_groups: string[];
  icon: string;
  revision?: number;
  confirm_credentials_reset?: boolean;
}

export type DiscoveryResult = {
  reachable: boolean;
  requires_confirmation: boolean;
  adapter_id: string;
  matched: boolean;
  version: string | null;
  product?: "navidrome";
  title: string | null;
};

export type DockerCandidate = {
  container_id: string; name: string; adapter_id: string; base_url: string; public_url?: string | null;
  port?: number; published?: boolean; image?: string; networks?: string[];
  source?: string; network_note?: string; service_id?: string | null; service_id_digest?: string; service_id_invalid?: boolean; adapter_id_invalid?: boolean; compose_project?: string | null; compose_service?: string | null;
};
export type DockerAssociationPlan = {
  container_id: string; container_name: string; compose_project?: string | null; compose_service?: string | null;
  image?: string | null; adapter_id: string; base_url: string; public_url?: string | null;
  matched_service_id?: string | null; match_reason?: string | null; state: 'matched' | 'ready' | 'needs_address' | 'needs_review';
  can_register: boolean; draft: ServiceUpdate; layout: { category: string; view: string; recommendation: string };
};
export type DockerAssociationResult = DockerAssociationPlan & {
  result: 'created' | 'already_registered' | 'needs_address' | 'needs_review' | 'error';
  message?: string;
};

export function object(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}
function stringOrNull(value: unknown): value is string | null {
  return value === null || typeof value === 'string';
}
function numberOrNull(value: unknown): value is number | null {
  return value === null || (typeof value === 'number' && Number.isFinite(value));
}
function allStrings(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((item: unknown) => typeof item === 'string');
}
export function isService(value: unknown): value is ServiceRecord {
  if (!object(value) || !object(value.health)) return false;
  const { health } = value;
  return typeof value.id === 'string'
    && typeof value.revision === 'number' && Number.isSafeInteger(value.revision) && value.revision >= 1
    && (value.config_revision === undefined || (typeof value.config_revision === 'number' && Number.isSafeInteger(value.config_revision) && value.config_revision >= 1 && value.config_revision <= value.revision))
    && typeof value.name === 'string'  && typeof value.icon === 'string' && typeof value.adapter_id === 'string'
    && typeof value.url === 'string' && stringOrNull(value.public_url)
    && (value.base_url === undefined || typeof value.base_url === 'string')
    && (value.favorite === undefined || typeof value.favorite === 'boolean')
    && (value.visibility === 'admin' || value.visibility === 'members' || value.visibility === 'groups')
    && (value.credential_mode === 'per-user' || value.credential_mode === 'shared')
    && (value.sso_revision === undefined || (typeof value.sso_revision === 'number' && Number.isSafeInteger(value.sso_revision)
      && value.sso_revision >= 1 && value.sso_revision <= Number(value.config_revision ?? value.revision)))
    && typeof value.credentials_configured === 'boolean'
    && (value.browser_bridge === undefined || typeof value.browser_bridge === 'boolean')
    && (value.allowed_groups === undefined || allStrings(value.allowed_groups))
    && (value.settings === undefined || object(value.settings))
    && typeof health.state === 'string' && numberOrNull(health.status_code)
    && numberOrNull(health.checked_at) && stringOrNull(health.error)
    && (health.last_success_at === undefined || numberOrNull(health.last_success_at));
}
function isDockerCandidate(value: unknown): value is DockerCandidate {
  return object(value) && typeof value.container_id === 'string' && typeof value.name === 'string'
    && typeof value.adapter_id === 'string' && typeof value.base_url === 'string'
    && (value.public_url === undefined || value.public_url === null || typeof value.public_url === 'string')
    && (value.port === undefined || (typeof value.port === 'number' && Number.isInteger(value.port) && value.port >= 1 && value.port <= 65535))
    && (value.published === undefined || typeof value.published === 'boolean')
    && (value.image === undefined || typeof value.image === 'string')
    && (value.networks === undefined || (Array.isArray(value.networks) && value.networks.every(item => typeof item === 'string')))
    && (value.source === undefined || typeof value.source === 'string')
    && (value.network_note === undefined || typeof value.network_note === 'string')
    && (value.service_id === undefined || value.service_id === null || typeof value.service_id === 'string')
    && (value.compose_project === undefined || value.compose_project === null || typeof value.compose_project === 'string')
    && (value.compose_service === undefined || value.compose_service === null || typeof value.compose_service === 'string');
}
function isDiscovery(value: unknown): value is DiscoveryResult {
  return object(value) && typeof value.reachable === 'boolean' && typeof value.requires_confirmation === 'boolean'
    && typeof value.adapter_id === 'string' && typeof value.matched === 'boolean'
    && stringOrNull(value.version) && (value.product === undefined || value.product === "navidrome") && stringOrNull(value.title);
}

export async function fetchJson(path: string, init: RequestInit = {}): Promise<unknown> {
  const headers = new Headers(init.headers);
  headers.set('Accept', 'application/json');
  if (init.body) headers.set('Content-Type', 'application/json');
  const response = await fetch(path, { ...init, headers, cache: 'no-store', credentials: 'same-origin' });
  const data: unknown = await response.json().catch(() => null);
  if (response.status === 401 && !init.signal?.aborted && typeof window !== 'undefined') window.dispatchEvent(new Event('nas:auth-expired'));
  if (!response.ok) {
    const detail = object(data) && (typeof data.message === 'string' ? data.message : data.error);
    throw new Error(typeof detail === 'string' ? detail : 'HTTP ' + response.status);
  }
  return data;
}
const base = '/api/services';
function unexpected(): never {
  throw new Error('服务接口返回的格式无效');
}
export async function listRegisteredServices(signal?: AbortSignal, expectedUser?:string): Promise<ServiceRecord[]> {
  const data = await fetchJson(base, { signal, headers:expectedUser?{'X-NAS-User-ID':expectedUser}:undefined });
  if (!object(data) || !Array.isArray(data.services) || !data.services.every(isService)) return unexpected();
  return data.services;
}
export async function discoverHttpService(url: string, adapterId: string): Promise<DiscoveryResult> {
  const data = await fetchJson(base + '/discover', { method: 'POST', body: JSON.stringify({ url, adapter_id: adapterId }) });
  if (!isDiscovery(data)) return unexpected();
  return data;
}
export async function discoverLocalDocker(): Promise<{ available: boolean; services: DockerCandidate[]; message?: string; truncated?: boolean }> {
  const data = await fetchJson(base + '/discover/docker');
  if (!object(data) || typeof data.available !== 'boolean' || !Array.isArray(data.services)
    || !data.services.every(isDockerCandidate) || (data.message !== undefined && typeof data.message !== 'string')) return unexpected();
  return {
    available: data.available,
    services: data.services,
    message: typeof data.message === 'string' ? data.message : undefined,
    truncated: typeof data.truncated === 'boolean' ? data.truncated : undefined,
  };
}
export async function saveRegisteredService(userId: string, serviceId: string | null, update: ServiceUpdate): Promise<ServiceRecord> {
  const path = serviceId ? base + '/' + encodeURIComponent(serviceId) : base;
  const data = await fetchJson(path, {
    method: serviceId ? 'PATCH' : 'POST', headers: { 'X-NAS-User-ID': userId }, body: JSON.stringify(update),
  });
  if (!object(data) || data.ok !== true || !isService(data.service)) return unexpected();
  return data.service;
}

function isDockerAssociationPlan(value: unknown): value is DockerAssociationPlan {
  return object(value) && typeof value.container_id === 'string' && typeof value.container_name === 'string'
    && typeof value.adapter_id === 'string' && typeof value.base_url === 'string'
    && (value.state === 'matched' || value.state === 'ready' || value.state === 'needs_address' || value.state === 'needs_review')
    && typeof value.can_register === 'boolean' && (value.match_reason === undefined || stringOrNull(value.match_reason))
    && object(value.draft) && object(value.layout) && typeof value.layout.category === 'string'
    && typeof value.layout.view === 'string' && typeof value.layout.recommendation === 'string';
}
function isDockerAssociationResult(value: unknown): value is DockerAssociationResult {
  return object(value)
    && (value.result === 'created' || value.result === 'already_registered'
      || value.result === 'needs_address' || value.result === 'error' || value.result === 'needs_review')
    && (value.message === undefined || typeof value.message === 'string')
    && isDockerAssociationPlan(value);
}

export async function previewDockerAssociations(userId: string, containerIds: string[], overrides: Record<string, Partial<DockerCandidate>> = {}): Promise<DockerAssociationPlan[]> {
  const data = await fetchJson(base + '/discover/docker/plan', {
    method: 'POST', headers: { 'X-NAS-User-ID': userId },
    body: JSON.stringify({ container_ids: containerIds, overrides }),
  });
  if (!object(data) || data.applied !== false || data.requires_confirmation !== true
      || !Array.isArray(data.plans) || !data.plans.every(isDockerAssociationPlan)) return unexpected();
  return data.plans;
}
export async function registerDockerAssociations(userId: string, containerIds: string[], overrides: Record<string, Partial<DockerCandidate>> = {}): Promise<DockerAssociationResult[]> {
  const data = await fetchJson(base + '/discover/docker/register', {
    method: 'POST', headers: { 'X-NAS-User-ID': userId },
    body: JSON.stringify({ container_ids: containerIds, overrides, confirm: true }),
  });
  if (!object(data) || data.applied !== true || data.requires_confirmation !== false
      || !Array.isArray(data.plans) || !data.plans.every(isDockerAssociationResult)) return unexpected();
  return data.plans;
}
