// 定义桌面渲染器的构建入口。
import { defineConfig } from "vite";
export default defineConfig({
  base: "./",
  worker:{format:"es"},
  build: { outDir: "dist", emptyOutDir: true },
});
