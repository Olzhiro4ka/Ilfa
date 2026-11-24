const names: Record<string, string> = {
  'local-operator': 'Сотрудник 1',
  'local-colleague': 'Сотрудник 2',
  'local-viewer': 'Наблюдатель',
}

export const demoEmployees = Object.entries(names)
export const employeeName = (id?: string | null) => id ? names[id] ?? id : 'Сотрудник клиники'
