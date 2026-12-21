*** Settings ***
Library           OperatingSystem
Library           SSHLibrary
Resource          api.resource

*** Variables ***
${SCENARIO}          install
${RUN_UI_TESTS}      false
${BASELINE_IMAGE}    ghcr.io/nethserver/n8n:0.0.6
# Credentials of the disposable QEMU cluster created by the shared runner.
${ADMIN_USER}        admin
${ADMIN_PASSWORD}    Nethesis,1234

*** Test Cases ***
Qualify the module on a disposable CI node
    Should Be True    $SCENARIO in ('install', 'update')
    IF    '${SCENARIO}' == 'update'
        Qualify Instance    ${BASELINE_IMAGE}
        Qualify Instance    ghcr.io/nethserver/n8n:0.0.4
    ELSE
        Qualify Instance    ${IMAGE_URL}
    END

*** Keywords ***
Qualify Instance
    [Arguments]    ${image}
    ${install}=    Checked Command    add-module ${image} 1
    ${module}=    Evaluate    ast.literal_eval($install)["module_id"]    modules=ast
    Should Match Regexp    ${module}    ^n8n[0-9]+$
    ${host}=    Set Variable    ${module}.example.com
    ${private_dir}=    Evaluate    tempfile.mkdtemp(prefix="n8n-test-")    modules=tempfile
    TRY
        IF    $RUN_UI_TESTS.lower() == 'true'
            Import Resource    ${CURDIR}/../skills/ns8-n8n-tests/check.resource
            Run Browser Checks    seed    ${module}    ${host}    ${private_dir}/fixture.json
        ELSE
            Run task    module/${module}/configure-module
            ...    {"host":"${host}","timezone":"UTC","http2https":true,"lets_encrypt":false}    decode_json=${False}
        END
        Wait Until Keyword Succeeds    2 min    3 s    Check Running Module    ${module}    ${host}
        IF    '${SCENARIO}' == 'update'
            Check Postgres Version    ${module}    16
            IF    $image == $BASELINE_IMAGE
                Exercise Failed Restore And Rollback    ${module}    ${host}
            END
            Checked Command    update-module --verbose ${IMAGE_URL} ${module}
            Checked Command    runagent -m ${module} podman volume exists pgsql-data
            IF    $image == $BASELINE_IMAGE
                Checked Command    update-module --force ${IMAGE_URL} ${module}
            END
        ELSE
            Checked Command    runagent -m ${module} systemctl --user restart n8n.service
        END
        Wait Until Keyword Succeeds    2 min    3 s    Check Running Module    ${module}    ${host}
        Check Postgres Version    ${module}    18
        Check Candidate Images    ${module}
        Checked Command    runagent -m ${module} sh -c 'test -r "$AGENT_INSTALL_DIR/skills/ns8-n8n-tests/check.resource" && test -r "$AGENT_INSTALL_DIR/skills/ns8-n8n-tests/SKILL.md"'
        IF    $RUN_UI_TESTS.lower() == 'true'
            Run Browser Checks    verify    ${module}    ${host}    ${private_dir}/fixture.json
        END
        IF    $image == $BASELINE_IMAGE
            ${module}=    Check Backup And Restore    ${module}    ${host}    ${private_dir}/fixture.json
        END
        # Keep the module available to the QEMU diagnostics job on failure.
        Checked Command    remove-module --no-preserve ${module}
    FINALLY
        Remove Directory    ${private_dir}    recursive=True
    END

Check Postgres Version
    [Arguments]    ${module}    ${major}
    ${version}=    Checked Command    runagent -m ${module} podman exec n8n-pgsql psql -U postgres -d n8n -Atc 'SHOW server_version_num'
    Should Start With    ${version}    ${major}

Exercise Failed Restore And Rollback
    [Arguments]    ${module}    ${host}
    # This row passes its CHECK on PG16 and fails during COPY on PG18.
    ${psql}=    Set Variable    runagent -m ${module} podman exec n8n-pgsql psql -v ON_ERROR_STOP=1 -U postgres -d n8n
    Checked Command    ${psql} -c "CREATE TABLE qa_rollback (n int CHECK (current_setting('server_version_num')::int < 180000)); INSERT INTO qa_rollback VALUES (1)"
    ${rc}=    Execute Command    update-module ${IMAGE_URL} ${module}    return_stdout=False    return_rc=True
    Should Not Be Equal As Integers    ${rc}    0
    Checked Command    runagent -m ${module} podman volume exists pgsql-data
    Checked Command    runagent -m ${module} podman volume exists pgsql-data-v18
    Execute Command    runagent -m ${module} systemctl --user start n8n.service
    Checked Command    ! runagent -m ${module} systemctl --user is-active --quiet n8n-server.service
    Checked Command    update-module ${BASELINE_IMAGE} ${module}
    Checked Command    runagent -m ${module} systemctl --user restart n8n.service
    Wait Until Keyword Succeeds    2 min    3 s    Check Running Module    ${module}    ${host}
    Check Postgres Version    ${module}    16
    Checked Command    ${psql} -c 'DROP TABLE qa_rollback'

Check Backup And Restore
    [Arguments]    ${module}    ${host}    ${fixture}
    ${uuid}=    Checked Command    runagent -m ${module} printenv MODULE_UUID
    ${ip}=    Checked Command    redis-cli --raw HGET node/1/vpn ip_address
    ${repo}=    Checked Command    api-cli run add-backup-repository --data '{"name":"QA","provider":"cluster","url":"webdav:http://${ip}:4694","password":"","parameters":{}}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])'
    ${bid}=    Run task    add-backup    {"name":"QA","repository":"${repo}","schedule":"yearly","retention":1,"instances":["${module}"],"enabled":true}
    Checked Command    runagent -m ${module} systemctl --user stop n8n.service
    ${rc}=    Execute Command    runagent -m ${module} module-backup ${bid}    return_stdout=False    return_rc=True
    Should Not Be Equal As Integers    ${rc}    0
    Checked Command    runagent -m ${module} podman volume exists pgsql-data
    Checked Command    runagent -m ${module} systemctl --user start n8n.service
    Wait Until Keyword Succeeds    2 min    3 s    Check Running Module    ${module}    ${host}
    Run task    run-backup    {"id":${bid}}    decode_json=${False}
    Wait Until Keyword Succeeds    30 s    2 s    Checked Command    ! runagent -m ${module} podman volume exists pgsql-data
    Checked Command    remove-module --no-preserve ${module}
    ${restore}=    Run task    restore-module    {"repository":"${repo}","path":"n8n/${uuid}","snapshot":"","node":1}
    ${restored}=    Set Variable    ${restore}[module_id]
    Should Match Regexp    ${restored}    ^n8n[0-9]+$
    ${new_uuid}=    Checked Command    runagent -m ${restored} printenv MODULE_UUID
    Should Be Equal    ${uuid}    ${new_uuid}
    Wait Until Keyword Succeeds    2 min    3 s    Check Running Module    ${restored}    ${host}
    Check Postgres Version    ${restored}    18
    IF    $RUN_UI_TESTS.lower() == 'true'
        # NS8 may allocate another instance number when restoring the same UUID.
        Evaluate    pathlib.Path($fixture).write_text(json.dumps(dict(json.loads(pathlib.Path($fixture).read_text()), mid=$restored)))    modules=json,pathlib
        Run Browser Checks    verify    ${restored}    ${host}    ${fixture}
    END
    RETURN    ${restored}

Checked Command
    [Arguments]    ${command}
    ${out}    ${error}    ${rc}=    Execute Command    ${command}    return_stderr=True    return_rc=True
    Should Be Equal As Integers    ${rc}    0    ${command} failed! ${error}
    RETURN    ${out}

Check Running Module
    [Arguments]    ${module}    ${host}
    ${cfg}=    Run task    module/${module}/get-configuration    {}
    Should Be Equal    ${cfg}[host]    ${host}
    Should Be Equal    ${cfg}[timezone]    UTC
    Should Be Equal    ${cfg}[http2https]    ${True}
    Should Be Equal    ${cfg}[lets_encrypt]    ${False}
    Checked Command    runagent -m ${module} systemctl --user is-active --quiet n8n.service
    FOR    ${unit}    IN    n8n-pgsql    n8n-server    n8n-runners
        Checked Command    runagent -m ${module} systemctl --user is-active --quiet ${unit}.service
        ${running}=    Checked Command    runagent -m ${module} podman inspect -f '{{.State.Running}}' ${unit}
        Should Be Equal    ${running}    true
    END
    Checked Command    runagent -m ${module} podman exec n8n-pgsql pg_isready -U postgres -d n8n
    Checked Command    curl -fksS --resolve '${host}:443:127.0.0.1' https://${host}/healthz/readiness
    ${redirect}=    Checked Command    curl -sS -o /dev/null -w '\%{redirect_url}' --resolve '${host}:80:127.0.0.1' http://${host}/
    Should Be Equal    ${redirect}    https://${host}/

Check Candidate Images
    [Arguments]    ${module}
    # A forced update can remove the leader's cached tag. Inspect the module's copy.
    ${images}=    Checked Command    runagent -m ${module} podman image inspect --format '{{index .Labels "org.nethserver.images"}}' ${IMAGE_URL}
    ${pins}=    Evaluate    {ref.rsplit('/', 1)[-1].split(':')[0]: ref for ref in $images.split()}
    FOR    ${container}    ${name}    IN    n8n-pgsql    postgres    n8n-server    n8n    n8n-runners    runners
        ${expected}=    Checked Command    runagent -m ${module} podman image inspect --format '{{.Id}}' ${pins}[${name}]
        ${running}=    Checked Command    runagent -m ${module} podman container inspect --format '{{.Image}}' ${container}
        Should Be Equal    ${running}    ${expected}
    END

Run Browser Checks
    [Arguments]    ${phase}    ${module}    ${host}    ${fixture}
    ${previous}=    Set Log Level    NONE
    TRY
        Exercise n8n    ${phase}    ${NODE_ADDR}    ${module}    ${host}
        ...    ${fixture}    ${ADMIN_USER}    ${ADMIN_PASSWORD}
    FINALLY
        Set Log Level    ${previous}
    END
