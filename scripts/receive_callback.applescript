use framework "Foundation"
use scripting additions

on open location callbackURL
    -- This background-only app relays Things MCP callback paths to the local listener.
    set callbackText to current application's NSString's stringWithString:callbackURL
    set prefix to "^things-mcp-callback-[a-f0-9]{12}://"
    set pattern to prefix & "127[.]0[.]0[.]1:[1-9][0-9]{0,4}/callbacks/[A-Za-z0-9_-]{32}/(success|error|cancel)([?][^[:cntrl:]#]*)?\\z"
    set matchRange to callbackText's rangeOfString:pattern options:(current application's NSRegularExpressionSearch)
    if |length| of matchRange is 0 then return
    set localURL to "http" & (text ((offset of ":" in callbackURL)) thru -1 of callbackURL)
    try
        -- The request may have timed out or the MCP server may have shut down.
        do shell script "/usr/bin/curl --disable --noproxy '*' --globoff --max-time 2 --output /dev/null -- " & quoted form of localURL
    end try
end open location
