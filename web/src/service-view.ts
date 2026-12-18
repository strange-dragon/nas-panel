// Only operate on services already authorized by the backend.
export const categoryLabels: Record<string, string> = {
  general: '通用', media: '影视', downloads: '下载', music: '音乐',
  infrastructure: '基础设施', games: '游戏',
};
type Entry = { name: string; adapter_id: string; favorite?: boolean };
type Manifest = { name: string; category: string };
export function filterServices<T extends Entry>(services: T[], manifests: Map<string, Manifest>,
  query: string, category: string, favoritesOnly: boolean): T[] {
  const term = query.trim().toLowerCase();
  return services.filter(service => {
    const manifest = manifests.get(service.adapter_id);
    const group = manifest?.category || 'general';
    return (!favoritesOnly || !!service.favorite) && (!category || category === group)
      && (!term || [service.name, service.adapter_id, manifest?.name, categoryLabels[group] || group]
        .some(value => value?.toLowerCase().includes(term)));
  }).sort((a, b) => Number(!!b.favorite) - Number(!!a.favorite) || a.name.localeCompare(b.name));
}
