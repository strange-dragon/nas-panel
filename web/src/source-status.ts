export type PanelSourceState = 'fresh' | 'stale' | 'unavailable' | 'disabled' | 'restricted';

export type PanelSourceMeta = {
  state: PanelSourceState;
  last_success: string | null;
};

export function sourceMessage(status: PanelSourceMeta | null | undefined, label: string): string | null {
  switch (status?.state) {
    case 'stale': return label + '采样已过期';
    case 'unavailable': return label + '暂不可用';
    case 'disabled': return label + '未启用';
    case 'restricted': return label + '仅管理员可见';
    default: return null;
  }
}
