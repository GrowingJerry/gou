const collections = {issue:'issues', defect:'defects', impact:'impacts'}
const severity = {S1:0, S2:1, S3:2, S4:3}

export function compareQualityItems(a, b) {
  const priority = item => severity[item.severity] ?? 2
  return Number(a.status === 'CLOSED') - Number(b.status === 'CLOSED') ||
    priority(a) - priority(b) || (a.due || '9999').localeCompare(b.due || '9999')
}

export function projectQualityItems(project) {
  if (project?.archived || project?.classification === 'CONTROLLED') return []
  return (project?.stages || []).flatMap(stage =>
    Object.entries(collections).flatMap(([kind, field]) =>
      (stage[field] || []).filter(item => item.status !== 'CLOSED').map(item => ({
        project, stage, kind, item, cleanup:stage.applicable === false || stage.status === 'CANCELLED'
      }))
    )
  ).sort((a,b) => compareQualityItems(a.item,b.item))
}
