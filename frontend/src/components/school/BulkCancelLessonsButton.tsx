'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { apiFetch } from '@/lib/api/client'

// "Annulla N lezioni": l'annullamento in blocco delle lezioni selezionate, lo
// stesso bottone in Lezioni e in Corsi → vedi lezioni. Clic → finestra di
// conferma → una DELETE /school/classes/{id}/ per lezione, la stessa chiamata
// di "Annulla lezione" sulla riga (rimborsa tutte, lezione "annullata", email
// "Lezione annullata dalla scuola").
// `lessons`: le decide la pagina, e devono essere solo le lezioni che il
// bottone di riga annullerebbe (mostrate e ancora "programmate"). Senza
// lezioni il bottone non compare.
// La conferma dice quello che dice il bottone di riga: quante allieve vengono
// rimborsate e, se fra le lezioni ce ne sono di già passate, quante sono
// (annullare una lezione tenuta davvero rimborserebbe chi c'era).
// `onDone(failedIds)`: le lezioni che non si è riusciti ad annullare. Il
// messaggio lo mostra la pagina (testo `bulkCancelFailed`), che le lascia
// selezionate per riprovare.
// `busy` sta nella pagina, non qui: la pagina del corso smonta tutto a ogni
// ricarica, e con lo stato qui dentro il bottone tornava cliccabile mentre il
// giro di annullamenti era ancora in corso (due giri sulle stesse lezioni).
// I testi stanno in `school.courses.detail`, dove sono nati.
export default function BulkCancelLessonsButton({
  lessons,
  busy,
  onBusyChange,
  onDone,
}: {
  lessons: { id: string; bookings: number; past: boolean }[]
  busy: boolean
  onBusyChange: (busy: boolean) => void
  onDone?: (failedIds: string[]) => void
}) {
  const t = useTranslations('school.courses.detail')
  const [showConfirm, setShowConfirm] = useState(false)
  // La selezione si è svuotata sotto la finestra aperta (un filtro raggiunto
  // da tastiera, un timer della pagina): si chiude davvero, altrimenti
  // ricomparirebbe da sola alla prossima lezione spuntata
  if (showConfirm && !lessons.length) setShowConfirm(false)

  async function cancelAll() {
    if (busy) return
    onBusyChange(true)
    setShowConfirm(false)
    const failed: string[] = []
    for (const { id } of lessons) {
      try { await apiFetch(`/school/classes/${id}/`, { method: 'DELETE' }) } catch { failed.push(id) }
    }
    onBusyChange(false)
    onDone?.(failed)
  }

  if (!lessons.length && !busy) return null
  const refunded = lessons.reduce((n, l) => n + l.bookings, 0)
  const past = lessons.filter(l => l.past).length
  return (
    <>
      <button
        onClick={() => setShowConfirm(true)}
        disabled={busy}
        className="flex items-center gap-2 px-4 py-2 bg-red-500 text-white rounded-lg text-sm font-medium hover:bg-red-600 transition disabled:opacity-50"
      >
        {busy ? t('cancelling') : t('cancelCount', { count: lessons.length })}
      </button>

      {showConfirm && lessons.length > 0 && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40">
          <div className="bg-white rounded-2xl shadow-xl p-6 max-w-sm w-full mx-4 space-y-4">
            <h3 className="font-semibold text-gray-900 text-base">{t('bulkCancelTitle', { count: lessons.length })}</h3>
            <p className="text-sm text-gray-500">{t('bulkCancelDesc', { count: refunded })}</p>
            {past > 0 && <p className="text-sm text-amber-700">{t('bulkCancelPast', { count: past })}</p>}
            <div className="flex gap-2 pt-1">
              <button onClick={cancelAll}
                className="flex-1 px-4 py-2.5 bg-red-500 text-white rounded-lg text-sm font-medium hover:bg-red-600 transition">
                {t('yesCancelAll')}
              </button>
              <button onClick={() => setShowConfirm(false)}
                className="flex-1 px-4 py-2.5 border border-gray-200 text-gray-600 rounded-lg text-sm hover:bg-gray-50 transition">
                {t('goBack')}
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  )
}
