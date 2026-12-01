# Tool shims resolve the project version when a managed command is run.
mise_shims=${MISE_DATA_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/mise}/shims
case :$PATH: in
    *:"$mise_shims":*) ;;
    *) export PATH="$mise_shims:$PATH" ;;
esac
unset mise_shims
