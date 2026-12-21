type CollectionMode = 'per-user' | 'shared';

// Use only existing normalized states. Never echo upstream text or infer browser reachability.
export function serviceDiagnosticHint(state: string, mode: CollectionMode, isAdmin: boolean): string | null {
  switch (state) {
    case 'http_credentials_blocked':
      return isAdmin ? '面板已阻止通过明文 HTTP 发送凭据。请编辑服务端地址，改用 HTTPS。'
        : '面板已阻止明文传输凭据，请联系管理员检查服务端地址。';
    case 'credentials_required':
    case 'invalid_credentials': {
      const action = state === 'credentials_required' ? '配置' : '重新核对';
      if (mode === 'per-user') return `请在服务卡片的「配置账号」中${action}你的采集账号。采集账号和 WebUI 登录是两回事。`;
      if (isAdmin) return `请在服务卡片的「配置账号」中${action}共享采集账号。采集账号和 WebUI 登录是两回事。`;
      return '请联系管理员检查共享采集账号。你无需重新登录 Panel。';
    }
    case 'unreachable':
      return isAdmin
        ? '请检查该服务是否运行，并确认 Panel 所在网络能访问已配置的服务端地址。浏览器能打开 WebUI 不代表 Panel 能连通。'
        : 'Panel 暂时连不到服务。你仍可尝试打开已配置的 WebUI；若持续异常，请联系管理员。';
    case 'disabled':
      return isAdmin ? '当前部署未启用数据采集；没有数据不代表没有运行中的服务。' : '当前部署未启用数据采集，可联系管理员确认。';
    case 'partial':
      return '部分数据未能读到；当前列表不完整，不代表完整统计。';
    case 'unavailable':
    case 'unhealthy':
      return isAdmin ? '请在服务卡片的「管理」中使用「检测连通性」，区分连接失败与服务响应异常。' : '服务数据暂时不可用；若持续异常，请联系管理员。';
    case 'manifest_only':
      return '当前集成仅提供配置说明，暂不提供实时采集数据。';
    default:
      return null;
  }
}
