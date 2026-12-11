import { Tag } from 'antd'

/**
 * Три состояния, а не два.
 *
 * null означает «не проверяли» — например, подпись выключена в настройках. Красное «нет»
 * на этом месте утверждало бы провал проверки, которой не было, а зелёное «да» — её успех.
 * Оба варианта одинаково врут, поэтому у состояния есть собственный вид.
 */
const BooleanTag: React.FC<{ value: boolean | null | undefined }> = ({ value }) => {
  if (value === null || value === undefined) {
    return <Tag>не проверялось</Tag>
  }
  return <Tag color={value ? 'green' : 'red'}>{value ? 'да' : 'нет'}</Tag>
}

export default BooleanTag
