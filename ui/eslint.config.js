import js from '@eslint/js';
import globals from 'globals';
import reactHooks from 'eslint-plugin-react-hooks';
import tseslint from 'typescript-eslint';

// Import direction: ui -> core, adapters -> core. core imports nothing from React, the DOM or three.
const uiLibs = [
  { name: 'react', message: 'core/ must not depend on React.' },
  { name: 'react-dom', message: 'core/ must not depend on React.' },
  { name: 'zustand', message: 'Use zustand/vanilla in core/ (no React).' },
  { name: 'three', message: 'core/ must not depend on three.js.' },
];
const domGlobals = ['window', 'document', 'localStorage', 'sessionStorage', 'navigator', 'fetch',
  'EventSource', 'XMLHttpRequest', 'HTMLElement', 'Image', 'requestAnimationFrame'].map((name) => ({
  name,
  message: 'core/ must not touch the DOM; go through a port.',
}));

export default tseslint.config(
  { ignores: ['dist', 'node_modules', 'test-results', 'playwright-report', 'screenshots'] },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    files: ['**/*.{ts,tsx,mjs,js}'],
    languageOptions: { globals: { ...globals.browser, ...globals.node } },
    plugins: { 'react-hooks': reactHooks },
    rules: {
      'react-hooks/rules-of-hooks': 'error',
      'react-hooks/exhaustive-deps': 'warn',
      '@typescript-eslint/no-unused-vars': ['error', { argsIgnorePattern: '^_', varsIgnorePattern: '^_' }],
    },
  },
  {
    files: ['src/core/**/*.ts'],
    ignores: ['src/core/**/*.test.ts'],
    rules: {
      'no-restricted-imports': ['error', {
        paths: uiLibs,
        patterns: [
          { group: ['react/*', 'react-dom/*', 'three/*'], message: 'core/ must stay framework free.' },
          { group: ['**/adapters/**', '**/ui/**', '../adapters', '../ui'], message: 'core/ must not import adapters/ or ui/.' },
        ],
      }],
      'no-restricted-globals': ['error', ...domGlobals],
    },
  },
  {
    files: ['src/core/**/*.test.ts'],
    rules: {
      'no-restricted-imports': ['error', {
        paths: uiLibs,
        patterns: [{ group: ['**/ui/**', '../ui'], message: 'core tests must not import ui/.' }],
      }],
    },
  },
  {
    files: ['src/adapters/**/*.ts'],
    rules: {
      'no-restricted-imports': ['error', {
        paths: uiLibs.filter((p) => p.name !== 'zustand'),
        patterns: [{ group: ['**/ui/**', '../ui'], message: 'adapters/ must not import ui/.' }],
      }],
    },
  },
  {
    files: ['src/ui/**/*.{ts,tsx}'],
    ignores: ['src/ui/**/*.test.tsx', 'src/ui/test-setup.ts'],
    rules: {
      'no-restricted-imports': ['error', {
        patterns: [{ group: ['**/adapters/**', '../adapters', '../../adapters'], message: 'ui/ talks to the API only through core use-cases.' }],
      }],
      'no-restricted-globals': ['error',
        { name: 'fetch', message: 'ui/ must not call fetch; dispatch a use-case.' },
        { name: 'EventSource', message: 'ui/ must not open streams; dispatch a use-case.' }],
    },
  },
);
