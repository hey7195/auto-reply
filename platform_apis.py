import time
import os
import re
import sys
from pathlib import Path

import requests
from loguru import logger
from browser_cookie_login import BrowserCookieLoginError, launch_browser_login_and_sync_env
from utils.platform_utils import generate_sign


def _site_name():
    return os.getenv("PLATFORM_SITE_NAME", "").strip()


class PlatformTokenError(RuntimeError):
    pass


class PlatformApis:
    def __init__(self):
        self.url = 'https://h5api.m.goofish.com/h5/mtop.taobao.idlemessage.pc.login.token/1.0/'
        self.session = requests.Session()
        self.risk_control_browser_login_attempted = False
        self.session.headers.update({
            'accept': 'application/json',
            'accept-language': 'zh-CN,zh;q=0.9',
            'cache-control': 'no-cache',
            'origin': 'https://www.goofish.com',
            'pragma': 'no-cache',
            'priority': 'u=1, i',
            'referer': 'https://www.goofish.com/',
            'sec-ch-ua': '"Not(A:Brand";v="99", "Google Chrome";v="133", "Chromium";v="133"',
            'sec-ch-ua-mobile': '?0',
            'sec-ch-ua-platform': '"Windows"',
            'sec-fetch-dest': 'empty',
            'sec-fetch-mode': 'cors',
            'sec-fetch-site': 'same-site',
            'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36',
        })
        
    def clear_duplicate_cookies(self):
        """清理重复的cookies"""
        # 创建一个新的CookieJar
        new_jar = requests.cookies.RequestsCookieJar()
        
        # 记录已经添加过的cookie名称
        added_cookies = set()
        
        # 按照cookies列表的逆序遍历（最新的通常在后面）
        cookie_list = list(self.session.cookies)
        cookie_list.reverse()
        
        for cookie in cookie_list:
            # 如果这个cookie名称还没有添加过，就添加到新jar中
            if cookie.name not in added_cookies:
                new_jar.set_cookie(cookie)
                added_cookies.add(cookie.name)
                
        # 替换session的cookies
        self.session.cookies = new_jar
        
        # 更新完cookies后，更新.env文件
        self.update_env_cookies()
        
    def update_env_cookies(self):
        """更新.env文件中的COOKIES_STR"""
        try:
            # 获取当前cookies的字符串形式
            cookie_str = '; '.join([f"{cookie.name}={cookie.value}" for cookie in self.session.cookies])
            
            # 读取.env文件
            env_path = Path(__file__).resolve().parent / '.env'
            if not os.path.exists(env_path):
                logger.warning(".env文件不存在，无法更新COOKIES_STR")
                return
                
            with open(env_path, 'r', encoding='utf-8') as f:
                env_content = f.read()
                
            # 使用正则表达式替换COOKIES_STR的值
            if 'COOKIES_STR=' in env_content:
                new_env_content = re.sub(
                    r'COOKIES_STR=.*', 
                    f'COOKIES_STR={cookie_str}',
                    env_content
                )
                
                # 写回.env文件
                with open(env_path, 'w', encoding='utf-8') as f:
                    f.write(new_env_content)
                    
                logger.debug("已更新.env文件中的COOKIES_STR")
            else:
                logger.warning(".env文件中未找到COOKIES_STR配置项")
        except Exception as e:
            logger.warning(f"更新.env文件失败: {str(e)}")

    def apply_cookie_string(self, cookie_str):
        from http.cookies import SimpleCookie

        cookie = SimpleCookie()
        cookie.load(cookie_str)

        self.session.cookies.clear()
        for key, morsel in cookie.items():
            self.session.cookies.set(key, morsel.value, domain='.goofish.com')

    def launch_browser_login_and_refresh_cookies(self, env_path=None):
        cookie_str = launch_browser_login_and_sync_env(env_path=env_path)
        self.apply_cookie_string(cookie_str)
        return cookie_str
        
    def hasLogin(self, retry_count=0):
        """调用hasLogin.do接口进行登录状态检查"""
        if retry_count >= 2:
            logger.error("Login检查失败，重试次数过多")
            return False
            
        try:
            url = 'https://passport.goofish.com/newlogin/hasLogin.do'
            params = {
                'appName': _site_name(),
                'fromSite': '77'
            }
            data = {
                'hid': self.session.cookies.get('unb', ''),
                'ltl': 'true',
                'appName': _site_name(),
                'appEntrance': 'web',
                '_csrf_token': self.session.cookies.get('XSRF-TOKEN', ''),
                'umidToken': '',
                'hsiz': self.session.cookies.get('cookie2', ''),
                'bizParams': 'taobaoBizLoginFrom=web',
                'mainPage': 'false',
                'isMobile': 'false',
                'lang': 'zh_CN',
                'returnUrl': '',
                'fromSite': '77',
                'isIframe': 'true',
                'documentReferer': 'https://www.goofish.com/',
                'defaultView': 'hasLogin',
                'umidTag': 'SERVER',
                'deviceId': self.session.cookies.get('cna', '')
            }
            
            response = self.session.post(url, params=params, data=data)
            res_json = response.json()
            
            if res_json.get('content', {}).get('success'):
                logger.debug("Login成功")
                # 清理和更新cookies
                self.clear_duplicate_cookies()
                return True
            else:
                logger.warning(f"Login失败: {res_json}")
                time.sleep(0.5)
                return self.hasLogin(retry_count + 1)
                
        except Exception as e:
            logger.error(f"Login请求异常: {str(e)}")
            time.sleep(0.5)
            return self.hasLogin(retry_count + 1)

    def get_token(self, device_id, retry_count=0, browser_login_attempted=False):
        browser_login_attempted = browser_login_attempted or self.risk_control_browser_login_attempted
        if retry_count >= 2:  # 最多重试3次
            logger.warning("获取token失败，尝试重新登陆")
            # 尝试通过hasLogin重新登录
            if self.hasLogin():
                logger.info("重新登录成功，重新尝试获取token")
                return self.get_token(device_id, 0, browser_login_attempted)  # 重置重试次数
            else:
                logger.error("重新登录失败，Cookie已失效")
                raise PlatformTokenError("Cookie已失效，请更新.env文件中的COOKIES_STR后重新启动")
            
        params = {
            'jsv': '2.7.2',
            'appKey': '34839810',
            't': str(int(time.time()) * 1000),
            'sign': '',
            'v': '1.0',
            'type': 'originaljson',
            'accountSite': _site_name(),
            'dataType': 'json',
            'timeout': '20000',
            'api': 'mtop.taobao.idlemessage.pc.login.token',
            'sessionOption': 'AutoLoginOnly',
            'spm_cnt': 'a21ybx.im.0.0',
        }
        data_val = '{"appKey":"444e9908a51d1cb236a27862abc769c9","deviceId":"' + device_id + '"}'
        data = {
            'data': data_val,
        }
        
        # 简单获取token，信任cookies已清理干净
        token = self.session.cookies.get('_m_h5_tk', '').split('_')[0]
        
        sign = generate_sign(params['t'], token, data_val)
        params['sign'] = sign
        
        try:
            response = self.session.post('https://h5api.m.goofish.com/h5/mtop.taobao.idlemessage.pc.login.token/1.0/', params=params, data=data)
            res_json = response.json()
            
            if isinstance(res_json, dict):
                ret_value = res_json.get('ret', [])
                # 检查ret是否包含成功信息
                if not any('SUCCESS::调用成功' in ret for ret in ret_value):
                    # 检测风控/限流错误
                    error_msg = str(ret_value)
                    if 'RGV587_ERROR' in error_msg or '被挤爆啦' in error_msg:
                        logger.error(f"❌ 触发风控: {ret_value}")
                        if browser_login_attempted:
                            logger.error("浏览器登录后仍触发风控，停止重复打开浏览器")
                            raise PlatformTokenError("浏览器登录后仍触发风控")
                        logger.error("🔴 将启动浏览器登录流程，请在消息页完成登录并通过滑块验证")
                        try:
                            self.risk_control_browser_login_attempted = True
                            self.launch_browser_login_and_refresh_cookies()
                            logger.success("✅ Cookie已自动更新，正在尝试重连...")
                            return self.get_token(device_id, 0, True)
                        except PlatformTokenError:
                            raise
                        except BrowserCookieLoginError as e:
                            logger.error(f"浏览器登录失败: {e}")
                            raise PlatformTokenError(f"浏览器登录失败: {e}") from e
                        except Exception as e:
                            logger.error(f"浏览器登录异常: {e}")
                            raise PlatformTokenError(f"浏览器登录异常: {e}") from e

                    logger.warning(f"Token API调用失败，错误信息: {ret_value}")
                    # 处理响应中的Set-Cookie
                    if 'Set-Cookie' in response.headers:
                        logger.debug("检测到Set-Cookie，更新cookie")  # 降级为DEBUG并简化
                        self.clear_duplicate_cookies()
                    time.sleep(0.5)
                    return self.get_token(device_id, retry_count + 1, browser_login_attempted)
                else:
                    logger.info("Token获取成功")
                    self.risk_control_browser_login_attempted = False
                    return res_json
            else:
                logger.error(f"Token API返回格式异常: {res_json}")
                return self.get_token(device_id, retry_count + 1, browser_login_attempted)
                
        except PlatformTokenError:
            raise
        except Exception as e:
            logger.error(f"Token API请求异常: {str(e)}")
            time.sleep(0.5)
            return self.get_token(device_id, retry_count + 1, browser_login_attempted)

    def query_order_detail_for_delivery(self, order_id):
        params = {
            'jsv': '2.7.2',
            'appKey': '34839810',
            't': str(int(time.time()) * 1000),
            'sign': '',
            'v': '1.0',
            'type': 'originaljson',
            'accountSite': _site_name(),
            'dataType': 'json',
            'timeout': '20000',
            'api': 'mtop.idle.web.trade.order.detail',
            'sessionOption': 'AutoLoginOnly',
        }
        data_val = '{"tid":"' + str(order_id) + '"}'
        token = self.session.cookies.get('_m_h5_tk', '').split('_')[0]
        params['sign'] = generate_sign(params['t'], token, data_val)

        response = self.session.post(
            'https://h5api.m.goofish.com/h5/mtop.idle.web.trade.order.detail/1.0/',
            params=params,
            data={'data': data_val},
        )
        res_json = response.json()
        ret_value = res_json.get('ret', [])
        if not any('SUCCESS' in ret for ret in ret_value):
            raise ValueError(f"query_order_detail_for_delivery failed: {ret_value}")

        data = res_json.get('data', {})
        order_info = {}
        for component in data.get('components', []):
            if component.get('render') == 'orderInfoVO':
                order_info = component.get('data', {})
                break

        order_info_list = order_info.get('orderInfoList', [])

        def pick_value(title):
            for row in order_info_list:
                if row.get('title') == title:
                    return row.get('value')
            return None

        return {
            'orderId': str(order_id),
            'orderStatus': data.get('status'),
            'orderStatusText': data.get('utArgs', {}).get('orderMainTitle') or data.get('utArgs', {}).get('orderStatusName'),
            'buyerUserId': str(data.get('peerUserId') or ''),
            'buyerNickname': pick_value('买家昵称'),
            'itemTitle': order_info.get('itemInfo', {}).get('title'),
            'actualPaid': order_info.get('itemInfo', {}).get('price'),
            'orderTime': pick_value('下单时间'),
        }
