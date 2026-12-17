import { ElMessageBox } from 'element-plus'

export function assignmentOptions(data) {
  return [...(data?.results || []), ...(data?.can_manage ? data.candidates || [] : []).map(person => ({ ...person, external: true }))]
}

// null means the operator cancelled; never send a command in that case.
export async function assignmentConsent(person) {
  if (!person?.external) return {}
  return await confirmImpact('加入项目并分派', `将 ${person.username} 加入当前项目，授予成员访问权限并分派任务。`) ? { confirm_add_member: true } : null
}

export async function confirmImpact(title, consequence) {
  try {
    await ElMessageBox.confirm(consequence, title, {
      type: 'warning', confirmButtonText: title, cancelButtonText: '取消',
      confirmButtonClass: 'el-button--danger', closeOnClickModal: false,
      autofocus: false,
    })
    return true
  } catch (reason) {
    if (reason === 'close' || reason === 'cancel') return false
    throw reason
  }
}
