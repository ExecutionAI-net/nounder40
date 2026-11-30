'use client'

import { useEffect, useState } from 'react'
import { useTranslations } from 'next-intl'
import { apiFetch } from '@/lib/api/client'
import { toISODate } from '@/lib/format-date'
import CalendarClient, { type Lesson, type TeacherOption, type StudentOption, type CourseOption, type Closure } from './CalendarClient'

/** Returns Monday–Sunday ISO strings for the current week */
function getCurrentWeekRange(): { from: string; to: string } {
  const today = new Date()
  const day = today.getDay()
  const monday = new Date(today)
  monday.setDate(today.getDate() - ((day + 6) % 7))
  const sunday = new Date(monday)
  sunday.setDate(monday.getDate() + 6)
  return { from: toISODate(monday), to: toISODate(sunday) }
}

export default function CalendarPage() {
  const t = useTranslations('school.calendar')
  const [lessons, setLessons] = useState<Lesson[]>([])
  const [teacherOptions, setTeacherOptions] = useState<TeacherOption[]>([])
  const [studentOptions, setStudentOptions] = useState<StudentOption[]>([])
  const [courses, setCourses] = useState<CourseOption[]>([])
  const [closures, setClosures] = useState<Closure[]>([])
  const [loaded, setLoaded] = useState(false)
  const [error, setError] = useState(false)
  // The week the first lessons are read for: the calendar is told, so it
  // knows which period the lessons it starts with belong to
  const [range] = useState(getCurrentWeekRange)

  useEffect(() => {
    async function load() {
      const { from, to } = range

      type TeachersResponse = { teachers: { teachers: { id: string; name: string } | null }[] }
      type StudentRow = { students: { id: string; name: string; first_name?: string; last_name?: string } }

      // Only the lessons feed is essential: filters and closures are lookup
      // data that a restricted role may not be allowed to read (403) — the
      // calendar must still render without them.
      const [lessonsData, teachersData, studentsData, coursesData, closuresData] = await Promise.all([
        apiFetch<Lesson[]>(`/school/lessons-feed/?from=${from}&to=${to}`),
        apiFetch<TeachersResponse>('/school/teachers/').catch((): TeachersResponse => ({ teachers: [] })),
        apiFetch<StudentRow[]>('/school/students/').catch((): StudentRow[] => []),
        apiFetch<CourseOption[]>('/school/courses/?active=true').catch((): CourseOption[] => []),
        apiFetch<Closure[]>('/school/closures/').catch((): Closure[] => []),
      ])

      setLessons(lessonsData)
      setTeacherOptions((teachersData.teachers ?? []).map(t => t.teachers).filter((t): t is TeacherOption => !!t))
      setStudentOptions((studentsData ?? []).map(r => r.students).filter(Boolean))
      setCourses((coursesData ?? []).map(c => ({ id: c.id, name: c.name, color: c.color })))
      setClosures(closuresData ?? [])
      setLoaded(true)
    }
    load().catch(() => setError(true))
  }, [range])

  if (error) return <div className="text-sm text-red-600">{t('loadError')}</div>
  if (!loaded) return <div className="text-sm text-gray-400">{t('loading')}</div>

  return (
    <CalendarClient
      initialLessons={lessons}
      initialRange={range}
      teacherOptions={teacherOptions}
      studentOptions={studentOptions}
      initialCourses={courses}
      initialClosures={closures}
    />
  )
}
