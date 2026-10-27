import octolab from "../assets/octolab_logo.webp";
import octomiro from "../assets/octomiro_logo.webp";

/** The Octomiro logo (475 x 103, transparent). Give the width; the height follows. */
export function OctomiroLogo({ width = 180, className = "" }: { width?: number; className?: string }) {
  return (
    <img src={octomiro} width={width} height={Math.round((width * 103) / 475)} alt="Octomiro"
      className={`octomiro-logo ${className}`} />
  );
}

/** The OctoLab mark (the octopus with the eye), as on the YOLO platform's sign-in page. */
export function OctoLabMark({ size = 56, className = "" }: { size?: number; className?: string }) {
  return (
    <img src={octolab} width={size} height={Math.round((size * 584) / 640)} alt="" aria-hidden="true"
      className={`octolab-mark ${className}`} />
  );
}
