import { RefineThemes } from '@refinedev/antd'
import { App as AntdApp, ConfigProvider, theme } from 'antd'
import ruRU from 'antd/locale/ru_RU'
import { createContext, PropsWithChildren, useEffect, useState } from 'react'

type ColorModeContextType = {
  mode: string
  setMode: () => void
}

export const ColorModeContext = createContext<ColorModeContextType>({} as ColorModeContextType)

export const ColorModeContextProvider: React.FC<PropsWithChildren> = ({ children }) => {
  // Ленивая инициализация: хранилище нужно один раз при первом рендере, а не на каждом.
  const [mode, setMode] = useState(() => localStorage.getItem('colorMode') || 'light')

  useEffect(() => {
    localStorage.setItem('colorMode', mode)
  }, [mode])

  const toggleColorMode = () => setMode(mode === 'light' ? 'dark' : 'light')

  const { darkAlgorithm, defaultAlgorithm } = theme

  return (
    <ColorModeContext.Provider value={{ setMode: toggleColorMode, mode }}>
      <ConfigProvider
        locale={ruRU}
        theme={{
          ...RefineThemes.Purple,
          algorithm: mode === 'light' ? defaultAlgorithm : darkAlgorithm,
        }}
      >
        {/*
          Обёртка antd App нужна ради диалогов подтверждения: статический Modal.confirm
          живёт вне дерева React и не видит ни темы, ни локали, поэтому в тёмном режиме
          окно приходило светлым. Через App.useApp() диалог наследует то же оформление,
          что и остальная панель.
        */}
        <AntdApp>{children}</AntdApp>
      </ConfigProvider>
    </ColorModeContext.Provider>
  )
}
