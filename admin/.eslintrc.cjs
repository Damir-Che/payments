/**
 * Правила стиля для панели.
 *
 * Половина кодовой базы жила без линтера вообще: проверялись только типы и сборка,
 * а порядок импортов, кавычки и длина строк держались на внимательности. Для проекта,
 * который заявлен как вычищенный, это дыра в самом заявлении.
 *
 * Набор намеренно скромный: то, что ловит ошибки и расхождение стиля, без вкусовщины.
 */
module.exports = {
  root: true,
  env: { browser: true, es2022: true },
  parser: '@typescript-eslint/parser',
  parserOptions: { ecmaVersion: 'latest', sourceType: 'module', ecmaFeatures: { jsx: true } },
  plugins: ['@typescript-eslint', 'react-hooks'],
  extends: [
    'eslint:recommended',
    'plugin:@typescript-eslint/recommended',
    'plugin:react-hooks/recommended',
    // Идёт последним: снимает правила, за которые отвечает Prettier.
    'prettier',
  ],
  // Конфигурационные файлы проверяются наравне с кодом. Пока они были исключены,
  // сам этот файл и vite.config.ts не проходили ни линтер, ни форматтер — и один
  // из них действительно лежал в репозитории неотформатированным при зелёном CI.
  ignorePatterns: ['dist', 'node_modules'],
  overrides: [
    {
      // Конфиги исполняются в node, а не в браузере: без этого module и process
      // объявляются неизвестными.
      files: ['*.cjs', 'vite.config.ts'],
      env: { node: true },
    },
    {
      files: ['*.cjs'],
      parserOptions: { sourceType: 'script' },
    },
  ],
  rules: {
    // Неиспользуемое — почти всегда след недоделанной правки. Аргументы с подчёркиванием
    // разрешены: в обработчиках antd первый параметр часто не нужен, но опустить его нельзя.
    '@typescript-eslint/no-unused-vars': ['error', { argsIgnorePattern: '^_' }],
    '@typescript-eslint/no-explicit-any': 'error',
  },
}
