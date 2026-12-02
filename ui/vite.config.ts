import react from '@vitejs/plugin-react';
import type { Plugin } from 'vite';
import { defineConfig } from 'vitest/config';

// Dev server proxies the API to a locally running pandora server.
const apiTarget = process.env.PANDORA_API_URL ?? 'http://localhost:8080';

// Version stamp: the git commit of the build (Dockerfile passes GIT_SHA). It is compiled into the
// bundle and written to dist/version.json, which the server reports as `ui_git_sha` in /healthz.
const gitSha = process.env.VITE_PANDORA_GIT_SHA || process.env.GIT_SHA || 'dev';

const versionFile = (): Plugin => ({
  name: 'pandora-version-file',
  apply: 'build',
  generateBundle() {
    this.emitFile({ type: 'asset', fileName: 'version.json', source: `${JSON.stringify({ git_sha: gitSha })}\n` });
  },
});

export default defineConfig({
  base: './',
  plugins: [react(), versionFile()],
  define: { __PANDORA_GIT_SHA__: JSON.stringify(gitSha) },
  server: {
    port: 5173,
    proxy: { '/api': { target: apiTarget, changeOrigin: true } },
  },
  build: { outDir: 'dist', sourcemap: true, chunkSizeWarningLimit: 1200 },
  test: {
    maxWorkers: 2,
    projects: [
      {
        extends: true,
        test: {
          name: 'core',
          environment: 'node',
          include: ['src/core/**/*.test.ts', 'src/adapters/**/*.test.ts'],
        },
      },
      {
        extends: true,
        test: {
          name: 'components',
          environment: 'jsdom',
          include: ['src/ui/**/*.test.tsx'],
          setupFiles: ['src/ui/test-setup.ts'],
        },
      },
    ],
  },
});
