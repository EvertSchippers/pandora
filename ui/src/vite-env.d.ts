/// <reference types="vite/client" />
interface ImportMetaEnv {
  /** "1" builds a bundle that always runs in demo mode (FakeApi). */
  readonly VITE_PANDORA_DEMO?: string;
  /** API base URL, default "/api/v1" (same origin). */
  readonly VITE_PANDORA_API_BASE?: string;
}
interface ImportMeta {
  readonly env: ImportMetaEnv;
}
