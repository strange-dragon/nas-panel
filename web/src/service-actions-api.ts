import { fetchJson, isService, object } from './service-api';
import type { ServiceRecord } from './service-api';
import { verificationLabel } from './service-setup-state';
import type { SetupVerification } from './service-setup-state';

type ServiceCredentialRevision = Pick<ServiceRecord, 'id' | 'revision'>;
type Draft = Record<string, string>;
type VerificationResult =
  | { saved: true; verification: 'verified'; service: ServiceRecord }
  | { saved: false; verification: Exclude<SetupVerification, 'verified'> };

const previewFields = [
  'haproxy_global', 'haproxy_common', 'haproxy_frontend', 'haproxy_backend',
  'haproxy_authelia_backend', 'authelia_access_control', 'authelia_oidc_client',
] as const;
export type OidcClientAuthMethod = 'client_secret_basic' | 'client_secret_post';
type ProvisionMode = 'oidc' | 'trusted_proxy' | 'forward_auth' | 'local';
type RuntimeFile = {
  path: string; kind: string; required: boolean; repository_owned: boolean; purpose: string;
};
type RuntimeMount = {
  source: string; target: string; read_only: boolean; owner_action: string;
};
type RequiredRuntime = {
  applied: false; managed_by: string; required_files: RuntimeFile[]; mounts: RuntimeMount[];
  haproxy: { minimum_version: string; required_features: string[] };
  authelia: { required: boolean; forward_auth_endpoint: string | null; config_managed_externally: boolean };
  reload: { manual_only: boolean; validate: string; reload: string; note: string };
};
export type ProvisionPreview = Record<(typeof previewFields)[number], string> & {
  auth_mode: ProvisionMode;
  oidc_client_auth_method?: OidcClientAuthMethod;
  service_id: string;
  warnings: string[];
  requires_manual_merge: true;
  applied: false;
  required_runtime: RequiredRuntime;
};

function invalidResponse(): never {
  throw new Error('服务操作返回的格式无效');
}

function servicePath(service: ServiceCredentialRevision): string {
  return '/api/services/' + encodeURIComponent(service.id);
}

function isVerification(value: unknown): value is SetupVerification {
  return typeof value === 'string' && Object.prototype.hasOwnProperty.call(verificationLabel, value);
}

function isMode(value: unknown): value is ProvisionMode {
  return value === 'oidc' || value === 'trusted_proxy' || value === 'forward_auth' || value === 'local';
}

export async function verifyServiceCredentials(
  userId: string, service: ServiceCredentialRevision, credentials: Draft,
): Promise<VerificationResult> {
  const data = await fetchJson(servicePath(service) + '/credentials/verify-and-save', {
    method: 'POST', headers: { 'X-NAS-User-ID': userId },
    body: JSON.stringify({ credentials, revision: service.revision }),
  });
  if (!object(data) || !isVerification(data.verification)) return invalidResponse();
  if (data.saved === false && data.ok === false && data.verification !== 'verified') {
    return { saved: false, verification: data.verification };
  }
  if (data.saved === true && data.ok === true && data.verification === 'verified'
      && isService(data.service) && data.service.id === service.id && data.service.revision > service.revision) {
    return { saved: true, verification: data.verification, service: data.service };
  }
  return invalidResponse();
}

export async function saveServiceCredentials(
  userId: string, service: ServiceCredentialRevision, credentials: Draft,
): Promise<void> {
  const data = await fetchJson(servicePath(service) + '/credentials', {
    method: 'PUT', headers: { 'X-NAS-User-ID': userId },
    body: JSON.stringify({ credentials, revision: service.revision }),
  });
  if (!object(data) || data.ok !== true || typeof data.credentials_configured !== 'boolean') return invalidResponse();
}

export function isReviewOnlyPreview(value: unknown): value is ProvisionPreview {
  return object(value) && isMode(value.auth_mode) && typeof value.service_id === 'string'
    && (value.oidc_client_auth_method === undefined || (value.auth_mode === 'oidc'
      && (value.oidc_client_auth_method === 'client_secret_basic' || value.oidc_client_auth_method === 'client_secret_post')))
    && value.requires_manual_merge === true && value.applied === false
    && Array.isArray(value.warnings) && value.warnings.every((item: unknown) => typeof item === 'string')
    && object(value.required_runtime)
    && value.required_runtime.applied === false
    && typeof value.required_runtime.managed_by === 'string'
    && Array.isArray(value.required_runtime.required_files)
    && Array.isArray(value.required_runtime.mounts)
    && object(value.required_runtime.haproxy)
    && Array.isArray(value.required_runtime.haproxy.required_features)
    && object(value.required_runtime.authelia)
    && object(value.required_runtime.reload)
    && value.required_runtime.reload.manual_only === true
    && typeof value.required_runtime.reload.validate === 'string'
    && typeof value.required_runtime.reload.reload === 'string'
    && previewFields.every(field => typeof value[field] === 'string');
}

export async function previewServiceConfig(
  userId: string, service: ServiceCredentialRevision, mode: string, signal?: AbortSignal,
): Promise<ProvisionPreview> {
  if (!isMode(mode)) throw new Error('请选择有效的认证模式');
  const data = await fetchJson(servicePath(service) + '/provision/preview', {
    method: 'POST', signal, headers: { 'X-NAS-User-ID': userId, 'X-NAS-Service-Revision': String(service.revision) },
    body: JSON.stringify({ auth_mode: mode }),
  });
  if (!object(data) || !isReviewOnlyPreview(data.preview) ||
      data.preview.service_id !== service.id || data.preview.auth_mode !== mode) return invalidResponse();
  return data.preview;
}
