import node from "@astrojs/node";
import { defineConfig } from "astro/config";

export default defineConfig({
  adapter: node({
    mode: "standalone",
  }),
  output: "server",
  security: {
    // Astro builds the request URL, which the form-submission origin check
    // compares with Origin, only from hosts listed here. Others fall back to
    // localhost:$PORT. 127.0.0.1 serves the CLI lanes and *.edge.localhost
    // the local Edge lane; a real deployment lists its own domain.
    allowedDomains: [
      { protocol: "http", hostname: "127.0.0.1" },
      { protocol: "http", hostname: "**.edge.localhost" },
    ],
  },
});
