import { useState } from 'react'
import { ChevronIcon } from './icons'

const tips = [
  'Give me one clear subject against a plain background. Even a dwarf has trouble forging a crowd!',
  'Leave a little space around your subject. I can’t forge the tip of a horn if it’s outside the frame.',
  'Drop a whole folder on the anvil and I’ll forge a separate asset from each image.',
  'Try Draft to check the silhouette before you spend time on textures.',
  'Got a favorite piece? Open it in the Library to inspect the mesh and export it.',
]

export function SmithTips() {
  const [index, setIndex] = useState(0)
  return (
    <aside className="smith-tips" aria-label="Blacksmith’s tips">
      <div className="smith-copy">
        <h2>Smith’s tip</h2>
        <p aria-live="polite"><span className="enter" key={index}>{tips[index]}</span></p>
      </div>
      <button className="btn icon ghost" aria-label="Next tip" title="Next tip" onClick={() => setIndex((index + 1) % tips.length)}>
        <ChevronIcon size={20} />
      </button>
    </aside>
  )
}
