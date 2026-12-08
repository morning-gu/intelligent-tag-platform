// 登录页：AntD 表单提交 login；成功跳工作台，失败原位 Alert 提示
// （401 detail 透传，即后端"用户名或密码错误"）。
import { Alert, Button, Form, Input } from 'antd'
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { login } from '../api/client'
import { BrandMark } from '../components/ui/Icons'

interface LoginFormValues {
  username: string
  password: string
}

export default function Login() {
  const navigate = useNavigate()
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function handleFinish(values: LoginFormValues) {
    setError(null)
    setSubmitting(true)
    try {
      await login(values.username, values.password)
      navigate('/', { replace: true })
    } catch (err) {
      // 密码错误/网络异常均原位提示；文案取后端 detail（见 client.readErrorDetail）
      setError(err instanceof Error ? err.message : '登录失败，请稍后重试')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="login-stage">
      <div className="login-card">
        <div className="login-header">
          <div className="login-logo">
            <BrandMark width={22} height={22} />
          </div>
          <h1 className="login-title">影视智能标签平台</h1>
          <p className="login-subtitle">内容打标、人工审核与质量评测工作台</p>
        </div>
        {error !== null && (
          <Alert type="error" title={error} showIcon style={{ marginBottom: 18 }} />
        )}
        <Form<LoginFormValues>
          layout="vertical"
          size="large"
          onFinish={handleFinish}
          disabled={submitting}
          requiredMark={false}
        >
          <Form.Item
            name="username"
            label="用户名"
            rules={[{ required: true, message: '请输入用户名' }]}
          >
            <Input placeholder="用户名" autoComplete="username" />
          </Form.Item>
          <Form.Item
            name="password"
            label="密码"
            rules={[{ required: true, message: '请输入密码' }]}
            style={{ marginBottom: 24 }}
          >
            <Input.Password placeholder="密码" autoComplete="current-password" />
          </Form.Item>
          <Button type="primary" htmlType="submit" block loading={submitting}>
            登录
          </Button>
        </Form>
      </div>
    </div>
  )
}
