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
// solo SE chiedere il numero vero. Lo si richiede quando cambiano periodo,
// `count` o `refreshKey` (la pagina che si ricarica da sola lo passa: una
// prenotazione tolta altrove cambia il numero vero senza cambiare `count`) e
// al primo clic, così la conferma dice il numero di quel momento.
export default function PurgeCancelledButton({
  from,
  to,
  count,
  courseId,
  refreshKey,
  onDone,
  className = '',
}: {
  from: string
  to: string
  count: number
  courseId?: string
  refreshKey?: unknown
  onDone?: (deleted: number) => void
  className?: string
}) {
  const t = useTranslations('school.deleteLesson')
  const [error, setError] = useState<string | null>(null)
  // La risposta del server e il periodo a cui risponde: quella di un altro
  // periodo non si mostra mai, quella dello stesso resta mentre si richiede
  const scope = `${from}|${to}|${courseId ?? ''}`
  const [answer, setAnswer] = useState<{ scope: string; n: number } | null>(null)
  const [asked, setAsked] = useState(0)
  useEffect(() => {
    if (count <= 0) return
    let alive = true
    const params = new URLSearchParams({ from, to, ...(courseId ? { course_id: courseId } : {}) })
    apiFetch<{ deletable: number }>(`/school/classes/purge-cancelled/?${params}`)
      .then(res => { if (alive) setAnswer({ scope, n: typeof res?.deletable === 'number' ? res.deletable : count }) })
      // senza risposta resta il numero che c'era, o quello della pagina come prima
      .catch(() => { if (alive) setAnswer(prev => (prev && prev.scope === scope ? prev : { scope, n: count })) })
    return () => { alive = false }
  }, [from, to, courseId, scope, count, refreshKey, asked])
  // null = il numero vero non è ancora arrivato
  const deletable = answer && answer.scope === scope ? answer.n : null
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
        onClick={() => { if (!armed) setAsked(n => n + 1); trigger() }}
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
