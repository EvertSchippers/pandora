// Version stamp of this bundle: the git commit it was built from (vite.config.ts injects it).
declare const __PANDORA_GIT_SHA__: string | undefined;

export const UI_GIT_SHA: string = typeof __PANDORA_GIT_SHA__ === 'string' && __PANDORA_GIT_SHA__ ? __PANDORA_GIT_SHA__ : 'dev';

export const shortSha = (sha: string | null | undefined): string => (sha ? sha.slice(0, 7) : 'unknown');
