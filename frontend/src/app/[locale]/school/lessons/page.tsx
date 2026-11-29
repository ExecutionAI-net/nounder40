'use client'

import { useEffect, useMemo, useState, useCallback } from 'react'
import CancelLessonButton from '@/components/school/CancelLessonButton'
import DeleteLessonButton from '@/components/school/DeleteLessonButton'
import PurgeCancelledButton from '@/components/school/PurgeCancelledButton'
import { useTranslations, useLocale } from 'next-intl'
import { Link } from '@/navigation'
import { formatDate } from '@/lib/format-date'
import { courseDisplayName } from '@/lib/lesson-type-name'
import { languageFlag } from '@/lib/languages'
import MultiSelectFilter from '@/components/ui/MultiSelectFilter'
import { apiFetch } from '@/lib/api/client'

// Vista tabellare di tutte le lezioni della scuola (elenco calendario).
type Row = {
  id: string
  date: string
  start_time: string
  end_time: string
  max_capacity: number
  current_bookings: number
  status: string
  course_id: string
  is_online: boolean
  language: string | null   // effective: lesson override or course language
  courses: { name: string | null; color: string; credit_cost: number; is_special_event?: boolean } | null
  lesson_types: { name_en: string | null; name_it: string | null; name_es?: string | null } | null
  teachers: { name: string } | null
  school_rooms: { name: string; school_locations: { name: string } | null } | null
}

type Tab = 'upcoming' | 'past' | 'all'

export default function SchoolLessonsPage() {
  const t = useTranslations('school.lessons')
  // la selezione multipla usa le stesse etichette di Corsi → lezioni
  const tBulk = useTranslations('school.courses.detail')
  const uiLocale = useLocale()
  const [schoolLang, setSchoolLang] = useState<string | null>(null)
  // nomi tipo lezione nella lingua del profilo scuola; date/etichette nella lingua UI
  const locale = uiLocale
  const nameLang = schoolLang ?? uiLocale
  const [rows, setRows] = useState<Row[]>([])
  const [loading, setLoading] = useState(true)
  const [tab, setTab] = useState<Tab>('upcoming')
  const [from, setFrom] = useState('')
  const [to, setTo] = useState('')
  const [course, setCourse] = useState<string[]>([])
  const [teacher, setTeacher] = useState<string[]>([])
  const [days, setDays] = useState<string[]>([])
  const [hours, setHours] = useState<string[]>([])
  const [locations, setLocations] = useState<string[]>([])
  const [room, setRoom] = useState<string[]>([])
  const [modes, setModes] = useState<string[]>([])
  const [booked, setBooked] = useState<string[]>([])

  // Selezione multipla → "Annulla N lezioni" (come in Corsi → lezioni)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [showBulkConfirm, setShowBulkConfirm] = useState(false)
  const [bulkProgress, setBulkProgress] = useState<{ done: number; total: number } | null>(null)
  const [bulkFailed, setBulkFailed] = useState(0)

  // Finestra del feed, ampia: 1 anno indietro / 1 anno avanti. Una sola
  // definizione: la usa il caricamento e anche "Elimina le annullate", che
  // deve cancellare esattamente le righe che la tabella conta.
  const feedRange = useMemo(() => {
    const past = new Date(); past.setFullYear(past.getFullYear() - 1)
    const future = new Date(); future.setFullYear(future.getFullYear() + 1)
    return { from: past.toISOString().split('T')[0], to: future.toISOString().split('T')[0] }
  }, [])

  // Fuori dall'effetto: dopo "Annulla lezione" la tabella si ricarica
  const load = useCallback(async () => {
    const [rowsData, school] = await Promise.all([
      apiFetch<Row[]>(`/school/lessons-feed/?from=${feedRange.from}&to=${feedRange.to}`),
      apiFetch<{ language?: string }>('/school/profile/').catch((): { language?: string } => ({})),
    ])
    setRows(rowsData)
    if (school.language) setSchoolLang(school.language)
    setLoading(false)
  }, [feedRange])

  useEffect(() => { load() }, [load])

  // il nome che la colonna Corso mostra: il corso, altrimenti il tipo di lezione
  const rowCourseName = useCallback((r: Row) => courseDisplayName(r.courses?.name, r.lesson_types, nameLang), [nameLang])
  const courseList = useMemo(() => [...new Set(rows.map(rowCourseName).filter(Boolean))].sort((a, b) => a.localeCompare(b)), [rows, rowCourseName])
  const teachers = useMemo(() => [...new Set(rows.map(r => r.teachers?.name).filter(Boolean))] as string[], [rows])
  const rooms = useMemo(() => [...new Set(rows.map(r => r.school_rooms?.name).filter(Boolean))] as string[], [rows])
  const locationList = useMemo(() => [...new Set(rows.map(r => r.school_rooms?.school_locations?.name).filter(Boolean))] as string[], [rows])
  const hourList = useMemo(() => [...new Set(rows.map(r => r.start_time?.slice(0, 5)).filter(Boolean))].sort() as string[], [rows])
  // i numeri di iscritte presenti (0, 1, 2…), in ordine numerico
  const bookedList = useMemo(() => [...new Set(rows.map(r => r.current_bookings))].sort((a, b) => a - b).map(String), [rows])

  // giorni della settimana presenti, con etichetta localizzata via Intl (nessuna traduzione necessaria)
  const WEEKDAY_KEYS = useMemo(() => ['sunday','monday','tuesday','wednesday','thursday','friday','saturday'], [])
  const rowWeekday = useMemo(() => (r: Row) => WEEKDAY_KEYS[new Date(r.date + 'T12:00:00').getDay()], [WEEKDAY_KEYS])
  const dayList = useMemo(() => {
    const sample: Record<string, string> = { monday: '2026-08-17', tuesday: '2026-08-18', wednesday: '2026-08-19', thursday: '2026-08-20', friday: '2026-08-21', saturday: '2026-08-22', sunday: '2026-08-23' }
    const present = new Set(rows.map(rowWeekday))
    return Object.entries(sample)
      .filter(([k]) => present.has(k))
      .map(([k, d]) => ({ value: k, label: new Date(d + 'T12:00:00').toLocaleDateString(locale, { weekday: 'long' }) }))
  }, [rows, rowWeekday, locale])

  const today = new Date().toISOString().split('T')[0]
  const filtered = useMemo(() => rows.filter(r => {
    if (tab === 'upcoming' && r.date < today) return false
    if (tab === 'past' && r.date >= today) return false
    if (from && r.date < from) return false
    if (to && r.date > to) return false
    if (course.length && !course.includes(rowCourseName(r))) return false
    if (teacher.length && !teacher.includes(r.teachers?.name ?? '')) return false
    if (days.length && !days.includes(rowWeekday(r))) return false
    if (hours.length && !hours.includes(r.start_time?.slice(0, 5) ?? '')) return false
    if (locations.length && !locations.includes(r.school_rooms?.school_locations?.name ?? '')) return false
    if (room.length && !room.includes(r.school_rooms?.name ?? '')) return false
    if (modes.length && !modes.includes(r.is_online ? 'online' : 'inperson')) return false
    if (booked.length && !booked.includes(String(r.current_bookings))) return false
    return true
  }).sort((a, b) => tab === 'past'
    ? (b.date + b.start_time).localeCompare(a.date + a.start_time)
    : (a.date + a.start_time).localeCompare(b.date + b.start_time)
  ), [rows, tab, from, to, course, teacher, days, hours, locations, room, modes, booked, today, rowWeekday, rowCourseName])

  // Una sola regola per "si può annullare", bottone di riga e selezione:
  // anche le passate mai svolte (stato ancora "programmata"), ma non un
  // evento speciale passato: lì DELETE annulla l'intero evento (biglietti
  // non rimborsati, email a tutte)
  const canCancel = useCallback((r: Row) => r.status === 'scheduled' && (r.date >= today || !r.courses?.is_special_event), [today])
  // La selezione vale solo per le righe mostrate: una lezione nascosta da un
  // filtro o dalla scheda non viene mai annullata in blocco
  const selectable = useMemo(() => filtered.filter(canCancel), [filtered, canCancel])
  const selectedRows = useMemo(() => selectable.filter(r => selected.has(r.id)), [selectable, selected])
  const allSelected = selectable.length > 0 && selectedRows.length === selectable.length

  function toggleSelect(id: string) {
    setSelected(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  function toggleSelectAll() {
    setSelected(prev => {
      const next = new Set(prev)
      selectable.forEach(r => { if (allSelected) next.delete(r.id); else next.add(r.id) })
      return next
    })
  }

  // Una DELETE per lezione, come il bottone di riga (rimborso + email +
  // stato "annullata"). Quelle non riuscite restano selezionate per riprovare.
  async function handleBulkCancel() {
    const ids = selectedRows.map(r => r.id)
    setShowBulkConfirm(false)
    setBulkFailed(0)
    setBulkProgress({ done: 0, total: ids.length })
    const failed: string[] = []
    try {
      for (const id of ids) {
        try { await apiFetch(`/school/classes/${id}/`, { method: 'DELETE' }) } catch { failed.push(id) }
        setBulkProgress(p => p && { ...p, done: p.done + 1 })
      }
      setSelected(new Set(failed))
      setBulkFailed(failed.length)
      await load()
    } finally {
      setBulkProgress(null)
    }
  }

  const inputCls = 'px-3 py-2 rounded-lg border border-gray-200 text-sm focus:outline-none focus:ring-2 focus:ring-[#6B1F3A]/20 bg-white'

  return (
    <div>
      <div className="mb-6 flex items-start justify-between gap-3 flex-wrap">
        <div>
          <h1 className="text-2xl font-bold text-gray-900">{t('title')}</h1>
          <p className="text-gray-500 text-sm mt-1">{t('subtitle')}</p>
        </div>
        <div className="flex items-start gap-2 flex-wrap">
          {/* Primo passo: annulla le lezioni selezionate nella tabella */}
          {(selectedRows.length > 0 || bulkProgress) && (
            <button
              type="button"
              onClick={() => setShowBulkConfirm(true)}
              disabled={!!bulkProgress}
              className="text-xs px-3 py-1.5 rounded-lg bg-red-500 text-white font-medium hover:bg-red-600 transition disabled:opacity-50"
            >
              {bulkProgress
                ? `${tBulk('cancelling')} ${bulkProgress.done}/${bulkProgress.total}`
                : tBulk('cancelCount', { count: selectedRows.length })}
            </button>
          )}
          {/* Secondo passo dopo l'annullamento: le annullate della finestra
              caricata spariscono da tutti i calendari */}
          <PurgeCancelledButton
            from={feedRange.from}
            to={feedRange.to}
            count={rows.filter(r => r.status === 'cancelled').length}
            onDone={load}
          />
        </div>
      </div>

      {/* Tabs */}
      <div className="inline-flex bg-gray-100 rounded-xl p-1 mb-4">
        {(['upcoming', 'past', 'all'] as Tab[]).map(k => (
          <button key={k} onClick={() => setTab(k)}
            className={`px-4 py-1.5 rounded-lg text-sm font-medium transition ${tab === k ? 'bg-white shadow text-gray-900' : 'text-gray-500'}`}>
            {t(`tab_${k}`)}
          </button>
        ))}
      </div>

      {/* Filtri */}
      <div className="flex flex-wrap items-center gap-2 mb-4">
        <div className="flex items-center gap-1.5">
          <label className="text-xs text-gray-400">{t('from')}</label>
          <input type="date" value={from} onChange={e => setFrom(e.target.value)} className={inputCls} />
        </div>
        <div className="flex items-center gap-1.5">
          <label className="text-xs text-gray-400">{t('to')}</label>
          <input type="date" value={to} onChange={e => setTo(e.target.value)} className={inputCls} />
        </div>
        {/* corso per primo, poi lo stesso ordine della pagina Corsi: insegnanti, giorni, orari, sedi, aule, modalità; in coda il numero di iscritte */}
        <MultiSelectFilter label={t('allCourses')} options={courseList.map(n => ({ value: n, label: n }))} selected={course} onChange={setCourse} />
        <MultiSelectFilter label={t('allTeachers')} options={teachers.map(n => ({ value: n, label: n }))} selected={teacher} onChange={setTeacher} />
        <MultiSelectFilter label={t('allDays')} options={dayList} selected={days} onChange={setDays} />
        <MultiSelectFilter label={t('allTimes')} options={hourList.map(h => ({ value: h, label: h }))} selected={hours} onChange={setHours} />
        <MultiSelectFilter label={t('allLocations')} options={locationList.map(n => ({ value: n, label: n }))} selected={locations} onChange={setLocations} />
        <MultiSelectFilter label={t('allRooms')} options={rooms.map(n => ({ value: n, label: n }))} selected={room} onChange={setRoom} />
        <MultiSelectFilter label={t('filterMode')} options={[{ value: 'inperson', label: t('modeInPerson') }, { value: 'online', label: t('modeOnline') }]} selected={modes} onChange={setModes} />
        <MultiSelectFilter label={t('filterBookings')} options={bookedList.map(n => ({ value: n, label: n }))} selected={booked} onChange={setBooked} />
        {(from || to || course.length > 0 || teacher.length > 0 || days.length > 0 || hours.length > 0 || locations.length > 0 || room.length > 0 || modes.length > 0 || booked.length > 0) && (
          <button onClick={() => { setFrom(''); setTo(''); setCourse([]); setTeacher([]); setDays([]); setHours([]); setLocations([]); setRoom([]); setModes([]); setBooked([]) }}
            className="text-xs text-gray-400 hover:text-gray-600 underline">
            {t('clearFilters')}
          </button>
        )}
      </div>

      {bulkFailed > 0 && (
        <div className="mb-4 p-3 bg-red-50 border border-red-200 rounded-lg text-sm text-red-700">{t('bulkCancelFailed', { count: bulkFailed })}</div>
      )}

      <div className="bg-white rounded-xl border border-gray-100 overflow-x-auto">
        {loading ? (
          <div className="p-8 text-center text-sm text-gray-400">{t('loading')}</div>
        ) : !filtered.length ? (
          <div className="p-8 text-center text-sm text-gray-400">{t('empty')}</div>
        ) : (
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-gray-100 bg-gray-50">
                <th className="pl-4 py-3 w-8">
                  <input
                    type="checkbox"
                    checked={allSelected}
                    onChange={toggleSelectAll}
                    disabled={!selectable.length || !!bulkProgress}
                    aria-label={tBulk('selectAll')}
                    title={tBulk('selectAll')}
                    className="block w-4 h-4 rounded border-gray-300 accent-brand cursor-pointer disabled:opacity-30 disabled:cursor-default"
                  />
                </th>
                {['colDate', 'colTime', 'colCourse', 'colTeacher', 'colRoom', 'colMode', 'colBookings', 'colStatus'].map(k => (
                  <th key={k} className="text-left px-4 py-3 text-xs text-gray-400 font-medium uppercase tracking-wide whitespace-nowrap">{t(k)}</th>
                ))}
                <th className="px-4 py-3" />
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-50">
              {filtered.map(r => (
                <tr key={r.id} className={`transition ${canCancel(r) && selected.has(r.id) ? 'bg-[#6B1F3A]/5' : 'hover:bg-gray-50'}`}>
                  {/* solo le annullabili si selezionano (stessa regola del bottone di riga) */}
                  <td className="pl-4 py-3 w-8">
                    <input
                      type="checkbox"
                      checked={canCancel(r) && selected.has(r.id)}
                      onChange={() => toggleSelect(r.id)}
                      disabled={!canCancel(r) || !!bulkProgress}
                      className="block w-4 h-4 rounded border-gray-300 accent-brand cursor-pointer disabled:opacity-30 disabled:cursor-default"
                    />
                  </td>
                  {/* data con giorno della settimana */}
                  <td className="px-4 py-3 whitespace-nowrap">
                    <span className="text-gray-400 capitalize">{new Date(r.date + 'T12:00:00').toLocaleDateString(locale, { weekday: 'short' })}</span>{' '}
                    {formatDate(r.date)}
                  </td>
                  <td className="px-4 py-3 whitespace-nowrap text-gray-600">{r.start_time?.slice(0, 5)}–{r.end_time?.slice(0, 5)}</td>
                  {/* nowrap come le altre colonne: la tabella scorre già in
                      orizzontale, senza nowrap questa colonna assorbiva tutta
                      la larghezza libera diventando il doppio del necessario */}
                  <td className="px-4 py-3 whitespace-nowrap">
                    <span className="inline-flex items-center gap-2">
                      <span className="w-2.5 h-2.5 rounded-full shrink-0" style={{ backgroundColor: r.courses?.color ?? '#6B1F3A' }} />
                      <span className="font-medium text-gray-900">{rowCourseName(r) || '—'}</span>
                      {r.language && <span title={r.language}>{languageFlag(r.language)}</span>}
                    </span>
                  </td>
                  <td className="px-4 py-3 text-gray-600 whitespace-nowrap">{r.teachers?.name ?? '—'}</td>
                  <td className="px-4 py-3 text-gray-600 whitespace-nowrap">
                    {r.school_rooms ? `${r.school_rooms.school_locations?.name ?? ''} — ${r.school_rooms.name}` : '—'}
                  </td>
                  {/* online o in sede */}
                  <td className="px-4 py-3 whitespace-nowrap text-gray-600">
                    {r.is_online ? t('modeOnline') : t('modeInPerson')}
                  </td>
                  {/* nobody booked = red, one = amber (Carlo, 2026-10-31); a cancelled lesson stays grey */}
                  <td className={`px-4 py-3 whitespace-nowrap ${r.status === 'cancelled' ? 'text-gray-400'
                    : r.current_bookings === 0 ? 'text-red-600 font-semibold'
                    : r.current_bookings === 1 ? 'text-amber-500 font-semibold' : 'text-gray-600'}`}>
                    {r.current_bookings}/{r.max_capacity}
                  </td>
                  <td className="px-4 py-3">
                    <span className={`text-xs px-2 py-0.5 rounded-full ${
                      r.status === 'scheduled' ? 'bg-green-100 text-green-700'
                        : r.status === 'cancelled' ? 'bg-red-100 text-red-600'
                        : 'bg-gray-100 text-gray-500'}`}>
                      {t(`status_${r.status}`)}
                    </span>
                  </td>
                  <td className="px-4 py-3 text-right whitespace-nowrap">
                    <div className="inline-flex items-center gap-2">
                      <Link href={`/school/attendance/${r.id}?from=lessons`} className="text-xs px-2.5 py-1 rounded-lg border border-gray-200 text-gray-600 hover:bg-gray-50">
                        {t('attendance')}
                      </Link>
                      <Link href={`/school/courses/${r.course_id}/classes/${r.id}?from=lessons`} className="text-xs text-gray-400 hover:text-gray-700">
                        {t('open')}
                      </Link>
                      {/* anche sulle passate: una lezione mai svolta (nessuna
                          presenza registrata, stato ancora "programmata") si
                          annulla e poi si elimina come una futura; quelle
                          svolte sono "completed" e restano (vedi canCancel) */}
                      {canCancel(r) && (
                        <CancelLessonButton lessonId={r.id} bookings={r.current_bookings} past={r.date < today} onDone={load} className="px-2.5 py-1" />
                      )}
                      {r.status === 'cancelled' && (
                        <DeleteLessonButton lessonId={r.id} onDone={load} className="px-2.5 py-1" />
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
      <p className="text-xs text-gray-400 mt-3">{t('countShown', { count: filtered.length })}</p>

      {/* Conferma dell'annullamento in blocco: dice quante allieve verranno
          rimborsate e se fra le selezionate ci sono lezioni già passate */}
      {showBulkConfirm && selectedRows.length > 0 && (() => {
        const refunded = selectedRows.reduce((n, r) => n + r.current_bookings, 0)
        const past = selectedRows.filter(r => r.date < today).length
        return (
          <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40">
            <div className="bg-white rounded-2xl shadow-xl p-6 max-w-sm w-full mx-4 space-y-4">
              <h3 className="font-semibold text-gray-900 text-base">{tBulk('bulkCancelTitle', { count: selectedRows.length })}</h3>
              <p className="text-sm text-gray-500">{t('bulkCancelBody', { count: refunded })}</p>
              {past > 0 && <p className="text-sm text-amber-700">{t('bulkCancelPast', { count: past })}</p>}
              <div className="flex gap-2 pt-1">
                <button onClick={handleBulkCancel}
                  className="flex-1 px-4 py-2.5 bg-red-500 text-white rounded-lg text-sm font-medium hover:bg-red-600 transition">
                  {tBulk('yesCancelAll')}
                </button>
                <button onClick={() => setShowBulkConfirm(false)}
                  className="flex-1 px-4 py-2.5 border border-gray-200 text-gray-600 rounded-lg text-sm hover:bg-gray-50 transition">
                  {tBulk('goBack')}
                </button>
              </div>
            </div>
          </div>
        )
      })()}
    </div>
  )
}
