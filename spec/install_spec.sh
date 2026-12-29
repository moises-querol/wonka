# shellcheck shell=bash disable=SC2034,SC2317,SC2329
UV_INSTALL="uv tool install --force --reinstall-package wonka-factory"

Describe 'install.sh'
    Describe 'functions'
        Include ./install.sh

        # The commands the mocked machine has, separated by spaces.
        TOOLS=""
        have() { [[ " $TOOLS " == *" $1 "* ]]; }
        id() { echo 1000; }
        sudo() { echo "sudo $*"; }
        brew() { echo "brew $*"; }

        Describe 'package_manager'
            Parameters
                "apt-get dnf brew" apt
                "dnf brew" dnf
                "brew" brew
                "git" ""
            End

            It "picks '$2' on a machine with $1"
                TOOLS="$1"
                When call package_manager
                The output should equal "$2"
            End
        End

        Describe 'install_dependencies'
            It 'installs nothing, and needs no package manager, when every tool is present'
                TOOLS="git gh curl podman pasta"
                When call install_dependencies ""
                The line 4 of output should equal "ok: podman"
                The line 5 of output should equal "ok: pasta"
                The lines of output should equal 5
            End

            It 'also needs make for a checkout'
                TOOLS="git gh curl podman pasta make"
                When call install_dependencies /checkout
                The line 6 of output should equal "ok: make"
            End

            It 'installs a missing make for a checkout'
                TOOLS="git gh curl podman pasta"
                PM=dnf
                When call install_dependencies /checkout
                The output should include "missing: make"
                The output should include "sudo dnf install -y make"
            End

            It 'installs podman and passt with apt, updating its lists first'
                TOOLS="git gh curl"
                PM=apt
                When call install_dependencies ""
                The output should include "missing: podman"
                The output should include "missing: pasta"
                The line 7 of output should equal "sudo apt-get update"
                The line 8 of output should equal "sudo apt-get install -y podman passt"
            End

            It 'installs podman and passt with dnf'
                TOOLS="git gh curl"
                PM=dnf
                When call install_dependencies ""
                The output should include "missing: podman"
                The output should include "missing: pasta"
                The line 7 of output should equal "sudo dnf install -y podman passt"
            End

            It 'installs without sudo as root'
                id() { echo 0; }
                dnf() { echo "dnf $*"; }
                TOOLS="git gh curl"
                PM=dnf
                When call install_dependencies ""
                The line 7 of output should equal "dnf install -y podman passt"
            End

            It 'leaves pasta to the Podman machine on Homebrew'
                TOOLS="git gh curl"
                PM=brew
                When call install_dependencies ""
                The line 5 of output should equal "missing: pasta; the sandbox needs a Podman machine, which provides it: podman machine init && podman machine start"
                The line 7 of output should equal "brew install podman"
                The lines of output should equal 7
            End

            It 'names what to install by hand without a package manager'
                TOOLS="git gh curl"
                PM=""
                When run install_dependencies ""
                The status should equal 1
                The output should include "missing: podman"
                The error should include "Install these by hand, then run this script again: podman passt"
            End
        End

        Describe 'install_wonka'
            uv() { echo "uv $* in $PWD"; }

            It 'installs the release from PyPI without a checkout'
                TOOLS="wonka"
                When call install_wonka ""
                The output should equal "$UV_INSTALL wonka-factory in $PWD"
            End

            It 'installs the checkout it is given'
                TOOLS="wonka"
                # In a subshell, as it changes folder.
                When run install_wonka /
                The output should equal "$UV_INSTALL . in /"
            End

            It 'says how to reach a wonka that is not on PATH'
                TOOLS=""
                When call install_wonka ""
                The output should include "uv tool update-shell"
                The output should include "wonka was installed but is not on your PATH yet."
            End
        End

        Describe 'run_setup'
            uv() { echo /nonexistent; }

            It 'skips setup without a terminal'
                terminal() { false; }
                When call run_setup
                The output should equal "Setup skipped: standard input is not a terminal. Run: wonka setup"
            End

            It 'goes on when setup fails'
                terminal() { true; }
                When call run_setup
                The output should equal "Setup reported problems above; fix them and run: wonka setup"
                The error should be present
            End
        End
    End

    Describe 'the whole script'
        BeforeEach 'new_machine git gh curl make podman pasta apt-get'
        AfterEach 'remove_machine'

        It 'installs the release when piped from GitHub, and upgrades it when run again'
            twice() { pipe_script && pipe_script; }
            When call twice
            The status should be success
            The output should include "Setup skipped: standard input is not a terminal."
            The output should include "Done. Next: wonka --help"
            The output should not include "make"
            The output should not include "Tab completion"
            The result of function installs should equal "$UV_INSTALL wonka-factory
$UV_INSTALL wonka-factory"
            The result of function setups should equal ""
        End

        It 'installs the checkout when run from one, and upgrades it when run again'
            twice() { run_script "$INSTALL_SH" && run_script "$INSTALL_SH"; }
            When call twice
            The status should be success
            The output should include "ok: make"
            The result of function installs should equal "$UV_INSTALL .
$UV_INSTALL ."
        End

        It 'installs the release when copied beside another project'
            beside_another_project() {
                mkdir "$MACHINE/other"
                printf '[project]\nname = "other-project"\n' > "$MACHINE/other/pyproject.toml"
                cp "$INSTALL_SH" "$MACHINE/other/install.sh"
                run_script "$MACHINE/other/install.sh"
            }
            When call beside_another_project
            The status should be success
            The output should include "Done. Next: wonka --help"
            The result of function installs should equal "$UV_INSTALL wonka-factory"
        End

        It 'stops before installing Wonka when a dependency cannot be installed'
            without_a_package_manager() {
                rm "$BIN/apt-get" "$BIN/podman"
                pipe_script
            }
            When call without_a_package_manager
            The status should equal 1
            The output should include "missing: podman"
            The error should include "No supported package manager found"
            The result of function installs should equal ""
        End

        It 'stops before setup when uv cannot install Wonka'
            with_a_failing_uv() {
                fake uv 'exit 2'
                pipe_script
            }
            When call with_a_failing_uv
            The status should equal 2
            The output should not include "Setup"
            The output should not include "Done."
        End

        It 'lets setup read the terminal when piped to bash from one'
            Skip if "util-linux's script command is missing" no_script_command
            on_a_terminal() {
                local script
                script="$(command -v script)"
                on_machine "$script" -qec "bash < '$INSTALL_SH'" /dev/null < /dev/null
            }
            When call on_a_terminal
            The status should be success
            The output should include "wonka reads a terminal"
            The result of function setups should equal "wonka setup"
        End
    End
End
