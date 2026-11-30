'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { apiFetch, ApiError } from '@/lib/api/client'

// "Annulla N lezioni": l'annullamento in blocco delle lezioni selezionate, lo
// stesso bottone in Lezioni e in Corsi → vedi lezioni. Clic → finestra di
// conferma → una DELETE /school/classes/{id}/ per lezione, la stessa chiamata
// di "Annulla lezione" sulla riga (rimborsa tutte, lezione "annullata", email
// "Lezione annullata dalla scuola").
// `lessons`: le decide la pagina, e devono essere solo le lezioni che il
// bottone di riga annullerebbe (mostrate e ancora "programmate"). Senza
// lezioni il bottone non compare.
// La conferma dice quante prenotazioni vengono rimborsate e, se fra le lezioni
// ce ne sono di già iniziate o passate, quante sono (annullare una lezione
// tenuta davvero rimborserebbe chi c'era). Perché quei numeri siano veri,
// prima di aprirsi la conferma fa ricaricare l'elenco alla pagina
// (`onBeforeConfirm`): con la pagina aperta da ore, una lezione "senza
// iscritte" può averne avute nel frattempo.
// `onDone({ cancelled, failed })`: la pagina toglie dalla selezione le
// annullate e mostra quante non ci sono riuscite (testo `bulkCancelFailed`);
// quelle restano selezionate per riprovare.
// `busy` sta nella pagina, non qui: la pagina del corso smonta tutto a ogni
// ricarica, e con lo stato qui dentro il bottone tornava cliccabile mentre il
// giro di annullamenti era ancora in corso (due giri sulle stesse lezioni).
// I testi stanno in `school.courses.detail`, dove sono nati.
export default function BulkCancelLessonsButton({
  lessons,
  busy,
  onBusyChange,
  onBeforeConfirm,
  onDone,
}: {
  lessons: { id: string; bookings: number; date: string; start_time: string }[]
  busy: boolean
  onBusyChange: (busy: boolean) => void
  onBeforeConfirm?: () => Promise<unknown>
  onDone?: (result: { cancelled: string[]; failed: string[] }) => void
}) {
  const t = useTranslations('school.courses.detail')
  const [showConfirm, setShowConfirm] = useState(false)
  const [checking, setChecking] = useState(false)
  // La selezione si è svuotata sotto la finestra aperta (un filtro raggiunto
  // da tastiera, un timer della pagina): si chiude davvero, altrimenti
  // ricomparirebbe da sola alla prossima lezione spuntata
  if (showConfirm && !lessons.length) setShowConfirm(false)

  async function openConfirm() {
    setChecking(true)
    // senza rete la conferma si apre lo stesso: gli annullamenti falliranno e
    // verranno segnalati
    try { await onBeforeConfirm?.() } catch { /* vedi sopra */ }
    setChecking(false)
    setShowConfirm(true)
  }

  async function cancelAll() {
    if (busy) return
    onBusyChange(true)
    setShowConfirm(false)
    const cancelled: string[] = []
    const failed: string[] = []
    for (const { id } of lessons) {
      try {
        await apiFetch(`/school/classes/${id}/`, { method: 'DELETE' })
        cancelled.push(id)
      } catch (err) {
        // 404: la lezione non c'è più (eliminata da un'altra scheda), niente da riprovare
        if (err instanceof ApiError && err.status === 404) cancelled.push(id)
        else failed.push(id)
      }
    }
    onBusyChange(false)
    onDone?.({ cancelled, failed })
  }

  if (!lessons.length && !busy) return null
  const refunded = lessons.reduce((n, l) => n + l.bookings, 0)
  // già iniziata, non solo "di ieri": una lezione di stamattina resta fra le
  // prossime e "programmata" finché non si fa l'appello
  const now = new Date()
  const past = lessons.filter(l => new Date(`${l.date}T${l.start_time}`) <= now).length
  return (
    <>
      <button
        onClick={openConfirm}
        disabled={busy || checking}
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
