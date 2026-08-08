package worker

import (
	"context"
	jobs "example.com/project/jobs"
)

type Queue struct{}

type Runner interface {
	Run(context.Context) error
}

func NewQueue(_ context.Context) *Queue {
	return &Queue{}
}

func (q *Queue) Drain() {}
