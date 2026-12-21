import React, { useState } from 'react';
import { Icon } from './primitives';

export const AlbumCover = ({ image, title, instanceId, preview = false, allowRemote = false }: {
  image?: string; title: string; instanceId?: string; preview?: boolean; allowRemote?: boolean;
}) => {
  const [failed, setFailed] = useState(false);
  const local = !!instanceId && typeof image === 'string'
    && /^\/api\/services\/([0-9a-f]{32})\/media\/os-[0-9a-f]{64}$/.exec(image)?.[1] === instanceId;
  const remote = allowRemote && typeof image === 'string' && /^https?:\\/\\//i.test(image);
  if (image && !failed && (local || preview || remote)) {
    return <img src={image} alt={title} loading="lazy" data-local-cover={local ? '1' : undefined}
      onError={local ? () => setFailed(true) : undefined}
      className="absolute inset-0 h-full w-full object-cover opacity-85 transition duration-300 group-hover:scale-[1.04] group-hover:opacity-100" />;
  }
  return <span className="absolute inset-0 grid place-items-center text-slate-500"><Icon name="music" className="h-8 w-8" /></span>;
};
