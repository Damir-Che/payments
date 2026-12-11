import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [react()],
  build: {
    // Ant Design тяжёлый сам по себе: сейчас около 1.31 МБ до сжатия и 408 КБ в gzip.
    // Он вынесен в отдельный чанк и меняется только при обновлении версии, поэтому
    // у клиента остаётся в кеше.
    //
    // Порог держится чуть выше фактического размера намеренно — он нужен, чтобы заметить
    // неожиданный рост, а не чтобы молчать про любой. Последний раз чанк подрос на сотню
    // килобайт, когда в фильтры добавили DatePicker, и это было видно ровно потому,
    // что порог стоял впритык. Подняли — значит проверили и знаем причину.
    chunkSizeWarningLimit: 1400,
    rollupOptions: {
      output: {
        // Вендоры разложены по отдельным чанкам: они меняются редко, поэтому у клиента
        // остаются в кеше, когда обновляется только код приложения.
        manualChunks: {
          react: ['react', 'react-dom', 'react-router-dom'],
          antd: ['antd', '@ant-design/icons'],
          refine: ['@refinedev/core', '@refinedev/antd', '@refinedev/react-router-v6'],
        },
      },
    },
  },
  server: {
    host: true,
    port: 5173,
  },
  preview: {
    host: true,
    port: 5173,
  },
})
