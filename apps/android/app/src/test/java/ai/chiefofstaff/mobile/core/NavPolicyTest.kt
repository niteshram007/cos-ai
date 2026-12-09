package ai.chiefofstaff.mobile.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Same cases as the desktop shell's tests (apps/desktop/src-tauri/src/workspace.rs). */
class NavPolicyTest {
    private val origin = Origin.of("https://172.16.5.123")!!
    private fun nav(url: String) = NavPolicy.decide(origin, url)

    @Test
    fun sameOriginPagesLoadInTheApp() {
        assertEquals(Nav.Allow, nav("https://172.16.5.123/app"))
        assertEquals(Nav.Allow, nav("https://172.16.5.123:443/app/memory?x=1#y"))
        assertEquals(Nav.Allow, nav("https://172.16.5.123/api/v1/auth/desktop?code=abc"))
        assertEquals(Nav.Allow, nav("about:blank"))
        assertEquals(Nav.Allow, nav("blob:https://172.16.5.123/6f1c"))
    }

    @Test
    fun otherOriginsLeaveTheApp() {
        assertEquals(Nav.External, nav("https://example.com/"))
        assertEquals(Nav.External, nav("http://172.16.5.123/app")) // plain http is another origin
        assertEquals(Nav.External, nav("https://172.16.5.123:8443/app"))
        assertEquals(Nav.External, nav("https://172.16.5.123.evil.example/app"))
        assertEquals(Nav.External, nav("mailto:someone@example.com"))
        assertEquals(Nav.External, nav("tel:+15551234"))
    }

    @Test
    fun dangerousSchemesAreBlocked() {
        assertEquals(Nav.Block, nav("intent://scan/#Intent;scheme=zxing;end"))
        assertEquals(Nav.Block, nav("file:///sdcard/secret.txt"))
        assertEquals(Nav.Block, nav("content://com.example/x"))
        assertEquals(Nav.Block, nav("javascript:alert(1)"))
        assertEquals(Nav.Block, nav("data:text/html,hi"))
        assertEquals(Nav.Block, nav("about:config"))
        assertEquals(Nav.Block, nav("blob:https://example.com/6f1c"))
        assertEquals(Nav.Block, nav("not a url"))
    }

    @Test
    fun shellActions() {
        assertEquals(Nav.Reauth, nav("https://172.16.5.123/__desktop/reauth"))
        assertEquals(Nav.Reauth, nav("https://172.16.5.123/__desktop/reauth/"))
        // Desktop-only actions have no meaning on the phone.
        assertEquals(Nav.Block, nav("https://172.16.5.123/__desktop/permissions"))
        assertEquals(Nav.Block, nav("https://172.16.5.123/__desktop"))
        assertEquals(Nav.Block, nav("https://172.16.5.123/__desktop/%72eauth"))
    }

    @Test
    fun loginPageMeansSignInAgain() {
        assertEquals(Nav.Login(null), nav("https://172.16.5.123/login"))
        assertEquals(Nav.Login(null), nav("https://172.16.5.123/login/"))
        assertEquals(
            Nav.Login("desktop_link_invalid"),
            nav("https://172.16.5.123/login?error=desktop_link_invalid"),
        )
        assertEquals(Nav.Allow, nav("https://172.16.5.123/login-help"))
    }

    @Test
    fun originParsing() {
        assertEquals(Origin("https", "cos.example", 443), Origin.of("HTTPS://COS.Example/x"))
        assertEquals(Origin("https", "cos.example", 8443), Origin.of("https://cos.example:8443"))
        assertNull(Origin.of("ftp://cos.example"))
        assertNull(Origin.of("https:///nohost"))
    }
}
