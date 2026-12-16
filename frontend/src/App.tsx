import { Navigate, Route, Routes, useParams } from 'react-router-dom'
import { Layout } from './components/Layout'
import { EmptyState, ErrorState } from './components/feedback'

function PlaceholderPage({
  title,
  description,
}: {
  title: string
  description: string
}) {
  return (
    <section className="space-y-6">
      <div>
        <p className="text-sm font-medium text-muted">Workspace</p>
        <h1 className="mt-2 text-3xl font-semibold tracking-tight text-ink">
          {title}
        </h1>
      </div>
      <EmptyState title={title} description={description} />
    </section>
  )
}

function DocumentDetailPage() {
  const { id } = useParams()

  return (
    <PlaceholderPage
      title="Document details"
      description={`Document ${id} details will appear here.`}
    />
  )
}

function NotFoundPage() {
  return (
    <ErrorState
      title="Page not found"
      message="The page you requested does not exist."
    />
  )
}

function App() {
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<Navigate to="/documents" replace />} />
        <Route
          path="/upload"
          element={
            <PlaceholderPage
              title="Upload"
              description="Document upload will be available here."
            />
          }
        />
        <Route
          path="/documents"
          element={
            <PlaceholderPage
              title="Documents"
              description="Your documents will appear here."
            />
          }
        />
        <Route path="/documents/:id" element={<DocumentDetailPage />} />
        <Route
          path="/search"
          element={
            <PlaceholderPage
              title="Search"
              description="Document search will be available here."
            />
          }
        />
        <Route path="*" element={<NotFoundPage />} />
      </Route>
    </Routes>
  )
}

export default App
