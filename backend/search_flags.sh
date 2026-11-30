# Parse the GPU startup flags before the Pod-specific environment file is sourced.
parse_search_flags() {
  search_flags=()
  city_selection=""
  while (( $# )); do
    case "$1" in
      --resident-cities|--index-precision|--view-agg|--pinned-fp16-top-k)
        [[ $# -ge 2 && "$2" != --* ]] || { echo "Missing value for $1" >&2; exit 2; }
        name="${1#--}"; name="${name//-/_}"
        search_flags+=("SEMANTIC_MAP_${name^^}=$2"); shift 2 ;;
      -*) echo "Unknown option $1" >&2; exit 2 ;;
      *) [[ -z "$city_selection" ]] || { echo "Only one city list is accepted" >&2; exit 2; }
         city_selection="$1"; shift ;;
    esac
  done
}
