import { defineConfig } from 'vite';

// One .env at the repo root serves both apps. Vite only exposes variables prefixed with VITE_
// to the browser, so TINYFISH_API_KEY / GEMINI_API_KEY in the same file never reach the client.
export default defineConfig({
  envDir: '..',
  server: { port: 5173, strictPort: true },
});
