import { Typography } from 'antd'

const { Text } = Typography

/**
 * Длинный идентификатор в компактном виде: показываются последние символы,
 * полное значение копируется по клику.
 */
export const ShortId: React.FC<{ value: string | number | null; length?: number }> = ({
  value,
  length = 8,
}) => {
  if (value === null || value === undefined || value === '') {
    return <Text>—</Text>
  }

  const asString = String(value)
  // Многоточие обязательно: без него «enum-15869-999999» превращается в
  // «num-15869-999999» — тоже похожее на идентификатор, но другое, и понять,
  // что строка обрезана, нельзя.
  const truncated = asString.length > length
  const visible = truncated ? `…${asString.slice(-length)}` : asString

  return (
    // tooltips принимает пару «до клика / после»: одной строкой подсказка не менялась,
    // и по ней нельзя было понять, скопировалось ли значение.
    <Text
      code
      copyable={{ text: asString, tooltips: [asString, 'Скопировано'] }}
      title={truncated ? asString : undefined}
      style={{ whiteSpace: 'nowrap' }}
    >
      {visible}
    </Text>
  )
}

export default ShortId
