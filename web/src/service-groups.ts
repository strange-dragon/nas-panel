import type { Group } from './types';

// Absent = historical automatic group; [] = explicitly empty. IDs never provide a URL, name or grant.
export const MAX_GROUP_MEMBERS = 64;
export function validGroupMembers(raw: unknown): raw is string[] {
  return Array.isArray(raw) && raw.length <= MAX_GROUP_MEMBERS && new Set(raw).size === raw.length
    && raw.every(id => typeof id === 'string' && /^[A-Za-z0-9_-]{1,128}$/.test(id));
}
export function selectGroupServices<T extends {id:string;group?:string;favorite?:boolean}>(
  group: Pick<Group,'id'|'serviceIds'>, visible: readonly T[],
): T[] {
  const chosen = group.serviceIds === undefined ? null : new Set(validGroupMembers(group.serviceIds) ? group.serviceIds : []);
  return visible.filter(s => chosen ? chosen.has(s.id) : group.id === 'apps' || s.group === group.id)
    .sort((a,b) => Number(!!b.favorite)-Number(!!a.favorite));
}
