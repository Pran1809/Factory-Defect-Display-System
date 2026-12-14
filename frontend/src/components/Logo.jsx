import logo from '../assets/sri-durga-logo.jpg'

/** The official company logo: the original image file, never redrawn, on a white plate that matches its background. */
export default function Logo({ className = '' }) {
  return (
    <span className={`logo ${className}`}>
      <img src={logo} width="501" height="106" alt="Sri Durga Engg. Works" draggable="false" />
    </span>
  )
}
