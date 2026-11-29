'use client'

import { useEffect, useState } from 'react'
import { useTranslations } from 'next-intl'
import { apiFetch } from '@/lib/api/client'
import { useArmedAction } from '@/lib/useArmedAction'

// "Elimina le annullate (N)": tutte le lezioni annullate nell'intervallo
// mostrato spariscono da ogni calendario. Backend:
// POST /school/classes/purge-cancelled/ {from, to, course_id?} — salta quelle
// con prenotazioni ancora confermate (vanno prima annullate davvero).
// Giallo, non grigio: deve saltare all'occhio in cima alla pagina (Carlo).
//
// Il numero sul bottone e nella conferma lo dà il server (GET sullo stesso
// indirizzo, stessa regola dell'eliminazione). `count` sono le annullate che
// la pagina ha in elenco: comprendono quelle che il server salta, quindi dice
// solo SE chiedere il numero vero e quando richiederlo (a ogni cambio).
export default function PurgeCancelledButton({
  from,
  to,
  count,
  courseId,
  onDone,
  className = '',
}: {
  from: string
  to: string
  count: number
  courseId?: string
  onDone?: (deleted: number) => void
  className?: string
}) {
  const t = useTranslations('school.deleteLesson')
  const [error, setError] = useState<string | null>(null)
  // null = il numero vero non è ancora arrivato
  const [deletable, setDeletable] = useState<number | null>(null)
  useEffect(() => {
    setDeletable(null)
    if (count <= 0) return
    let alive = true
    const params = new URLSearchParams({ from, to, ...(courseId ? { course_id: courseId } : {}) })
    apiFetch<{ deletable: number }>(`/school/classes/purge-cancelled/?${params}`)
      .then(res => { if (alive) setDeletable(typeof res?.deletable === 'number' ? res.deletable : count) })
      // senza risposta resta il numero della pagina, come prima
      .catch(() => { if (alive) setDeletable(count) })
    return () => { alive = false }
  }, [from, to, courseId, count])
  const shown = deletable ?? count
  const { armed, busy, trigger } = useArmedAction(async () => {
    setError(null)
    try {
      const res = await apiFetch<{ deleted: number }>('/school/classes/purge-cancelled/', {
        method: 'POST',
        body: JSON.stringify({ from, to, ...(courseId ? { course_id: courseId } : {}) }),
      })
      onDone?.(res?.deleted ?? 0)
    } catch {
      setError(t('errorFailed'))
    }
  }, { confirm: () => t('bulkConfirm', { count: shown }) })

  // niente da eliminare: nessuna annullata, o solo annullate che restano
  // (presenze o prenotazioni ancora attive)
  if (count <= 0 || deletable === 0) return null
  return (
    // finché il numero vero non arriva il bottone tiene il posto senza vedersi
    <span className={`inline-flex flex-col items-start gap-1 ${deletable === null ? 'invisible' : ''}`}>
      <button
        type="button"
        onClick={trigger}
        disabled={busy || deletable === null}
        title={t('hint')}
        className={`text-xs px-3 py-1.5 rounded-lg transition disabled:opacity-50 ${
          armed ? 'bg-amber-500 text-white hover:bg-amber-600' : 'bg-amber-50 border border-amber-300 text-amber-700 hover:bg-amber-100'
        } ${className}`}
      >
        {busy ? t('deleting') : armed ? t('armed') : t('bulk', { count: shown })}
      </button>
      {error && <span className="text-[11px] text-red-500">{error}</span>}
    </span>
  )
}
