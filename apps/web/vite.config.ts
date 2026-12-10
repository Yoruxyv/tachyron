import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

import tailwindcss from '@tailwindcss/vite';
import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

const apiTarget = process.env.TACHYRON_API_URL ?? 'http://127.0.0.1:8000';

export default defineConfig({
  build: { license: { fileName: 'notices/bundled-js.md' } },
  plugins: [
    react(),
    tailwindcss(),
    {
      name: 'tachyron:asset-notices',
      apply: 'build',
      generateBundle() {
        // Vite's license report skips CSS assets and virtual helper modules.
        for (const [fileName, sourcePath] of [
          ['tailwindcss.txt', './node_modules/tailwindcss/LICENSE'],
          ['vite.md', './node_modules/vite/LICENSE.md'],
        ] as const) {
          this.emitFile({
            type: 'asset',
            fileName: `notices/${fileName}`,
            source: readFileSync(new URL(sourcePath, import.meta.url)),
          });
        }
      },
    },
  ],
  resolve: { alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) } },
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: {
      '/health': apiTarget,
      '/api': apiTarget,
    },
  },
  preview: { host: '127.0.0.1' },
});
